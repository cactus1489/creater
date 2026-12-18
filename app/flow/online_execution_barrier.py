"""Local, fail-closed writer serialization; never an execution permission.

Explicitly initialized domain manifests bind all five stores. No DB/JSON state
migration, controller, browser, transport or automatically created binding.
The domain directory and its ancestors require trusted OS ACLs.
"""
from contextlib import contextmanager
import errno
from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import threading
import uuid


class BarrierError(ValueError):
    pass


class BarrierBusy(BarrierError):
    pass


_ROLES=frozenset(('approval','ledger','run','coordinator','execution'))
_MANIFEST='.online-execution-domain.json'
_LOCK='.online-execution.lock'
_FILENAMES={'approval':'approvals.json','ledger':'cost_ledger.json','run':'online_runs.json',
            'coordinator':'online_cost_coordination.json','execution':'executions.sqlite3'}
_registry={}
_registry_lock=threading.Lock()
_local=threading.local()


def _need(condition,code='ONLINE_BARRIER_BINDING_INVALID'):
    if not condition: raise BarrierError(code)


def _canonical(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=True)


def _digest(value): return hashlib.sha256(_canonical(value).encode()).hexdigest()


def _path(value,*,directory=False):
    path=Path(value)
    _need(path.is_absolute() and '..' not in path.parts and path!=Path(path.anchor)
          and not str(path).startswith(('\\\\','//'))
          and not any(':' in part for part in path.parts[1:]),'ONLINE_BARRIER_PATH_INVALID')
    if os.name=='nt':
        import ctypes
        _need(ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor))==3,'ONLINE_BARRIER_PATH_INVALID')
    for part in (*reversed(path.parents),path):
        info=part.lstat()
        _need(not stat.S_ISLNK(info.st_mode)
              and not getattr(info,'st_file_attributes',0)&stat.FILE_ATTRIBUTE_REPARSE_POINT,
              'ONLINE_BARRIER_PATH_INVALID')
        if part==path:
            _need(stat.S_ISDIR(info.st_mode) if directory else
                  stat.S_ISREG(info.st_mode) and info.st_nlink==1,'ONLINE_BARRIER_PATH_INVALID')
    _need(path.resolve()==path,'ONLINE_BARRIER_PATH_INVALID')
    return path


def _stores(root,stores):
    _need(type(stores) is dict and set(stores)==_ROLES)
    paths={role:_path(path,directory=True) for role,path in stores.items()}
    _need(all(path!=root and path.is_relative_to(root) for path in paths.values()))
    values=list(paths.values())
    _need(all(not a.is_relative_to(b) and not b.is_relative_to(a)
              for index,a in enumerate(values) for b in values[index+1:]))
    return {role:os.path.normcase(str(path)) for role,path in paths.items()}


def _read(root):
    path=_path(root/_MANIFEST)
    _path(root/_LOCK)
    with path.open('rb') as stream: raw=stream.read(65537)
    _need(len(raw)<=65536)
    def unique(pairs):
        result={}
        for key,value in pairs:
            _need(key not in result)
            result[key]=value
        return result
    data=json.loads(raw,object_pairs_hook=unique)
    _need(type(data) is dict and set(data)=={'schema_version','domain_id','purpose','stores','sha256'}
          and type(data['schema_version']) is int and data['schema_version']==1
          and type(data['domain_id']) is str and len(data['domain_id'])==32
          and all(c in '0123456789abcdef' for c in data['domain_id']))
    _need(data['purpose'] in ('test','local_diagnostic','production'))
    payload={key:value for key,value in data.items() if key!='sha256'}
    _need(data['sha256']==_digest(payload) and _stores(root,data['stores'])==data['stores'])
    _need((root/_LOCK).stat().st_size==1)
    return data


def _open_lock(path): return path.open('r+b',buffering=0)


@contextmanager
def _native_lock(path):
    stream=_open_lock(path)
    locked=False
    try:
        before=path.stat()
        opened=os.fstat(stream.fileno())
        _need((before.st_dev,before.st_ino)==(opened.st_dev,opened.st_ino)
              and opened.st_nlink==1 and opened.st_size==1,'ONLINE_BARRIER_LOCK_INVALID')
        stream.seek(0)
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            locked=True
        except OSError as error:
            winerror=getattr(error,'winerror',None)
            busy=(winerror==33 or winerror is None and error.errno==errno.EACCES) if os.name=='nt' else error.errno in (errno.EACCES,errno.EAGAIN)
            if busy: raise BarrierBusy('ONLINE_BARRIER_BUSY') from None
            raise
        yield
    finally:
        pending=sys.exc_info()[0] is not None
        cleanup_failed=False
        try:
            if locked:
                stream.seek(0)
                if os.name=='nt':
                    import msvcrt
                    msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(),fcntl.LOCK_UN)
        except OSError: cleanup_failed=True
        finally:
            try: stream.close()
            except OSError: cleanup_failed=True
        if cleanup_failed and not pending:
            raise BarrierError('ONLINE_BARRIER_CLEANUP_FAILED') from None


@contextmanager
def inner_lock_scope():
    """Mark a store/job/submission lock so outer-lock inversions fail closed."""
    count=getattr(_local,'inner',0)
    _local.inner=count+1
    try: yield
    finally: _local.inner=count


class OnlineExecutionBarrier:
    @property
    def domain_id(self): return self._binding['domain_id']

    @property
    def purpose(self): return self._binding['purpose']

    def __init__(self,directory):
        try:
            self.directory=_path(directory,directory=True)
            self.manifest_path=self.directory/_MANIFEST
            self.lock_path=self.directory/_LOCK
            self._binding=_read(self.directory)
        except BarrierError: raise
        except (OSError,ValueError,TypeError):
            raise BarrierError('ONLINE_BARRIER_BINDING_UNAVAILABLE') from None

    @classmethod
    def initialize(cls,directory,*,stores,purpose):
        """Explicit bootstrap. Never replace an existing manifest or lock."""
        try:
            root=_path(directory,directory=True)
            _need(purpose in ('test','local_diagnostic','production'))
            _need(not any(os.path.lexists(root/name) for name in _FILENAMES.values()),
                  'ONLINE_BARRIER_STORAGE_OVERLAP')
            for parent in root.parents:
                if os.path.lexists(parent/_MANIFEST):
                    binding=_read(parent)
                    _need(not any(root.is_relative_to(Path(path)) for path in binding['stores'].values()),
                          'ONLINE_BARRIER_STORAGE_OVERLAP')
                    if purpose=='production':
                        _need(binding['purpose']=='production','ONLINE_BARRIER_NON_PRODUCTION_DOMAIN')
            configured=_stores(root,stores)
            if os.path.lexists(root/_MANIFEST):
                result=cls(root)
                _need(result._binding['stores']==configured and result._binding['purpose']==purpose)
                return result
            lock_fd=os.open(root/_LOCK,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
            with os.fdopen(lock_fd,'wb',buffering=0) as stream:
                _need(stream.write(b'0')==1); os.fsync(stream.fileno())
            payload=dict(schema_version=1,domain_id=uuid.uuid4().hex,purpose=purpose,stores=configured)
            raw=_canonical({**payload,'sha256':_digest(payload)}).encode()
            manifest_fd=os.open(root/_MANIFEST,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
            with os.fdopen(manifest_fd,'wb',buffering=0) as stream:
                _need(stream.write(raw)==len(raw)); os.fsync(stream.fileno())
            return cls(root)
        except BarrierError: raise
        except (OSError,ValueError,TypeError):
            raise BarrierError('ONLINE_BARRIER_INITIALIZATION_FAILED') from None

    def require_production(self):
        """Purpose assertion only, never a generation/execution permission."""
        with self.hold():
            _need(self._binding['purpose']=='production','ONLINE_BARRIER_NON_PRODUCTION_DOMAIN')

    @contextmanager
    def hold(self):
        acquired=False
        body_error=False
        lock=None
        try:
            key=(os.getpid(),os.path.normcase(str(self.directory)))
            active=getattr(_local,'active',None)
            if active is not None and active!=key:
                raise BarrierError('ONLINE_BARRIER_CROSS_DOMAIN_NESTING')
            if active is None and getattr(_local,'inner',0):
                raise BarrierError('ONLINE_BARRIER_LOCK_ORDER')
            with _registry_lock:
                lock=_registry.setdefault(key,threading.RLock())
            acquired=lock.acquire(blocking=False)
            if not acquired: raise BarrierBusy('ONLINE_BARRIER_BUSY')
            _need(_read(self.directory)==self._binding)
            if active==key:
                try: yield self
                except BaseException:
                    body_error=True
                    raise
                _need(_read(self.directory)==self._binding)
            else:
                with _native_lock(self.lock_path):
                    _need(_read(self.directory)==self._binding)
                    _local.active=key
                    try:
                        try: yield self
                        except BaseException:
                            body_error=True
                            raise
                        _need(_read(self.directory)==self._binding)
                    finally: _local.active=None
        except BarrierError: raise
        except (OSError,ValueError,TypeError):
            if body_error: raise
            raise BarrierError('ONLINE_BARRIER_ACCESS_FAILED') from None
        finally:
            if acquired: lock.release()


@contextmanager
def writer_guard(directory,role):
    """Discover a mandatory ancestor binding on every direct writer call."""
    try:
        store=_path(directory,directory=True)
        _need(role in _ROLES)
        roots=[root for root in (store,*store.parents) if os.path.lexists(root/_MANIFEST)]
        _need(bool(roots),'ONLINE_BARRIER_DOMAIN_REQUIRED')
        barrier=OnlineExecutionBarrier(roots[0])
        _need(barrier._binding['stores'][role]==os.path.normcase(str(store)))
        for parent in roots[1:]:
            parent_binding=_read(parent)
            _need(not any(store.is_relative_to(Path(path)) for path in parent_binding['stores'].values()),
                  'ONLINE_BARRIER_STORAGE_OVERLAP')
    except BarrierError: raise
    except (OSError,ValueError,TypeError):
        raise BarrierError('ONLINE_BARRIER_BINDING_UNAVAILABLE') from None
    with barrier.hold(): yield barrier


@contextmanager
def store_guard(directory,role,error_type,busy_type):
    """Translate barrier failures into the Store's existing safe exception family."""
    try:
        with writer_guard(directory,role): yield
    except BarrierBusy as error:
        raise busy_type(str(error)) from None
    except BarrierError as error:
        raise error_type(str(error)) from None


def guarded_writer(role,error_type,busy_type):
    def decorate(function):
        @wraps(function)
        def guarded(self,*args,**kwargs):
            validate_store(self,role,error_type)
            with store_guard(self.directory,role,error_type,busy_type):
                return function(self,*args,**kwargs)
        return guarded
    return decorate


def validate_store(store,role,error_type):
    """Do not lock one directory while a mutable Store path targets another."""
    if store.path != Path(store.directory)/_FILENAMES[role]:
        raise error_type('ONLINE_BARRIER_BINDING_INVALID')


def require_writer(directory,role,error_type):
    """Low-level writes must already own the barrier; never acquire it late."""
    try:
        if getattr(_local,'active',None) is None:
            raise BarrierError('ONLINE_BARRIER_WRITER_NOT_OWNED')
        with writer_guard(directory,role): pass
    except BarrierError as error:
        raise error_type(str(error)) from None


def validate_append_only(current,candidate,error_type):
    """Reject stale/replaced JSON histories BEFORE publication.

    This is not writer authorization or protection against direct filesystem
    replacement. Callers must already own their normal barrier/write boundary.
    No sidecar state, schema migration or hash-based authority is introduced.
    """
    code='ONLINE_STATE_ROLLBACK_OR_REWRITE'
    def need(value):
        if not value: raise error_type(code)
    need(type(current) is dict and type(candidate) is dict and set(current)==set(candidate))
    history='records' if 'records' in current else 'events'
    need(history in current)
    need(_canonical({key:value for key,value in current.items() if key!=history})
         ==_canonical({key:value for key,value in candidate.items() if key!=history}))
    def extends(old,new):
        need(type(old) is list and type(new) is list and len(new)>=len(old))
        # Dataclass-produced tuples and JSON-loaded lists serialize identically.
        need(_canonical(new[:len(old)])==_canonical(old))
    if history=='records':
        need(type(current[history]) is dict and type(candidate[history]) is dict)
        for key,rows in current[history].items():
            need(key in candidate[history])
            extends(rows,candidate[history][key])
    else:
        extends(current[history],candidate[history])


def reject_legacy_write(path):
    """Keep generic Fake/Pipeline JSON APIs away from Online-owned state.

    This applies to this version's API, not old binaries or direct OS writers.
    Reserved filenames remain denied even when a domain binding is missing.
    """
    path=Path(path)
    reserved={name.casefold() for name in (*_FILENAMES.values(),_MANIFEST,_LOCK,
                                          'executions.sqlite3-journal')}
    _need(path.name.casefold() not in reserved,'ONLINE_STATE_DEDICATED_WRITER_REQUIRED')
    for root in path.parents:
        if os.path.lexists(root/_MANIFEST):
            binding=_read(root)
            _need(not any(path.is_relative_to(Path(directory)) for directory in binding['stores'].values()),
                  'ONLINE_STATE_DEDICATED_WRITER_REQUIRED')
