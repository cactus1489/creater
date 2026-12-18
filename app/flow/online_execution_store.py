"""Authoritative local contract CAS records, NEVER an execution capability.

Only explicit initialize creates a DB. Supply an existing dedicated, ACL-protected
local directory. SQLite transactions do not make other JSON stores atomic/fresh.
"""
from contextlib import contextmanager
from dataclasses import asdict, dataclass
import hashlib
import os
from pathlib import Path
import sqlite3
import stat
import sys
import uuid

from app.flow.online_approval import canonical, identifier
from app.flow.online_execution_barrier import guarded_writer, store_guard, require_writer, inner_lock_scope, validate_store
from app.flow.online_execution_contract import (
    ExecutionBinding, ExecutionState, OnlineExecutionContract, assert_successor,
)


class ExecutionStoreError(ValueError):
    """Safe error code only; never disclose paths or SQLite exception text."""


class ExecutionStoreBusy(ExecutionStoreError):
    pass


class ExecutionStoreConflict(ExecutionStoreError):
    pass


@dataclass(frozen=True)
class StoreResult:
    contract: OnlineExecutionContract
    changed: bool

    @property
    def executed(self): return False

    @property
    def submission_allowed(self): return False


@dataclass(frozen=True)
class IntegrityResult:
    ok: bool
    execution_count: int
    consumption_count: int
    sqlite_version: str
    journal_mode: str
    synchronous: int

    @property
    def executed(self): return False

    @property
    def submission_allowed(self): return False


_SCHEMA = (
    'CREATE TABLE store_metadata (singleton INTEGER PRIMARY KEY CHECK(singleton=1), schema_version INTEGER NOT NULL CHECK(schema_version=1), namespace TEXT NOT NULL, store_id TEXT NOT NULL)',
    'CREATE TABLE executions (logical_job_id TEXT PRIMARY KEY NOT NULL, online_job_id TEXT UNIQUE NOT NULL, submission_attempt_id TEXT UNIQUE NOT NULL, binding_json TEXT NOT NULL, reservation_amount TEXT NOT NULL, approved_max_cost TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision BETWEEN 1 AND 64), state TEXT NOT NULL, consumed INTEGER CHECK(consumed IN (0,1)), snapshot TEXT NOT NULL)',
    'CREATE TABLE execution_events (logical_job_id TEXT NOT NULL REFERENCES executions(logical_job_id), revision INTEGER NOT NULL, event_json TEXT NOT NULL, previous_sha256 TEXT NOT NULL, sha256 TEXT NOT NULL, PRIMARY KEY(logical_job_id,revision))',
    'CREATE TABLE attempt_consumptions (logical_job_id TEXT PRIMARY KEY NOT NULL REFERENCES executions(logical_job_id), online_job_id TEXT UNIQUE NOT NULL, submission_attempt_id TEXT UNIQUE NOT NULL, revision INTEGER NOT NULL, binding_sha256 TEXT NOT NULL, event_sha256 TEXT NOT NULL, FOREIGN KEY(logical_job_id,revision) REFERENCES execution_events(logical_job_id,revision) DEFERRABLE INITIALLY DEFERRED)',
)
_NAMESPACE = 'online_execution_store_v1'


def _need(value, code='EXECUTION_STORE_CORRUPT'):
    if not value: raise ExecutionStoreError(code)


def _sha(value): return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _read_authorizer(action,arg1,arg2,database,source):
    """Defense for Store-owned read handles only, not another SQLite connection."""
    if action in (sqlite3.SQLITE_SELECT,sqlite3.SQLITE_READ,sqlite3.SQLITE_FUNCTION,
                  sqlite3.SQLITE_TRANSACTION,sqlite3.SQLITE_RECURSIVE):
        return sqlite3.SQLITE_OK
    if action==sqlite3.SQLITE_PRAGMA and arg2 is None and arg1.lower() in (
            'query_only','journal_mode','synchronous','foreign_keys','trusted_schema',
            'integrity_check','foreign_key_check'):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


class OnlineExecutionStore:
    def __init__(self, directory):
        try:
            self.directory = Path(directory)
            self.path = self.directory / 'executions.sqlite3'
            self._paths()
        except (OSError, ValueError, TypeError):
            raise ExecutionStoreError('EXECUTION_STORE_PATH_INVALID') from None

    def _paths(self):
        root = self.directory
        _need(root.is_absolute() and '..' not in root.parts and root != Path(root.anchor)
              and not str(root).startswith(('\\\\','//')) and root.is_dir(), 'EXECUTION_STORE_PATH_INVALID')
        if os.name == 'nt':
            import ctypes
            _need(ctypes.windll.kernel32.GetDriveTypeW(str(root.anchor)) == 3,
                  'EXECUTION_STORE_PATH_INVALID')
            _need(all(':' not in part for part in root.parts[1:]), 'EXECUTION_STORE_PATH_INVALID')
        for part in (*reversed(root.parents), root, *root.iterdir()):
            info = part.lstat()
            _need(not stat.S_ISLNK(info.st_mode)
                  and not getattr(info,'st_file_attributes',0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                  'EXECUTION_STORE_PATH_INVALID')
            if part.parent == root:
                _need(part.name in ('executions.sqlite3','executions.sqlite3-journal')
                      and stat.S_ISREG(info.st_mode) and info.st_nlink == 1,
                      'EXECUTION_STORE_PATH_INVALID')
        _need(root.resolve() == root, 'EXECUTION_STORE_PATH_INVALID')

    @contextmanager
    def _connection(self, *, write=False, initializing=False):
        if write:
            with store_guard(self.directory,'execution',ExecutionStoreError,ExecutionStoreBusy):
                with self._connection_locked(write=write,initializing=initializing) as connection:
                    yield connection
        else:
            # SQLite may need to roll back a hot journal after a killed writer.
            # Such recovery is itself a write and must own the shared barrier.
            if (self.directory/'executions.sqlite3-journal').exists():
                with store_guard(self.directory,'execution',ExecutionStoreError,ExecutionStoreBusy):
                    with self._connection_locked(write=True): pass
            with self._connection_locked(write=False,initializing=initializing) as connection:
                yield connection

    @contextmanager
    def _connection_locked(self, *, write=False, initializing=False):
        connection = None
        try:
            validate_store(self,'execution',ExecutionStoreError)
            _need(not initializing or write,'EXECUTION_STORE_INITIALIZATION_DENIED')
            if write: require_writer(self.directory,'execution',ExecutionStoreError)
            self._paths()
            _need(self.path.is_file(), 'EXECUTION_STORE_MISSING')
            # URI is generated exclusively from a validated fixed filename. Never
            # accept a caller URI, SQL statement, DB filename or pragma value.
            mode='rw' if write else 'ro'
            connection = sqlite3.connect(self.path.as_uri()+'?mode='+mode, uri=True,
                                         timeout=0.2, isolation_level=None)
            connection.enable_load_extension(False)
            connection.execute('PRAGMA trusted_schema=OFF')
            connection.execute('PRAGMA foreign_keys=ON')
            _need(connection.execute('PRAGMA journal_mode').fetchone()[0] == 'delete',
                  'EXECUTION_STORE_JOURNAL_INVALID')
            connection.execute('PRAGMA synchronous=EXTRA')
            _need(connection.execute('PRAGMA synchronous').fetchone()[0] == 3)
            if not write: connection.execute('PRAGMA query_only=ON')
            connection.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            if not initializing: self._verify(connection)
            if not write: connection.set_authorizer(_read_authorizer)
            with inner_lock_scope():
                yield connection
                self._paths()
                connection.commit()
        except ExecutionStoreError:
            raise
        except sqlite3.IntegrityError:
            raise ExecutionStoreConflict('EXECUTION_STORE_CONFLICT') from None
        except sqlite3.Error as error:
            code = getattr(error,'sqlite_errorcode',0) & 255
            if code in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED):
                raise ExecutionStoreBusy('EXECUTION_STORE_BUSY') from None
            # A COMMIT error may have an ambiguous durable outcome. Never grant
            # permission/retry submission; re-open and inspect the current DB.
            raise ExecutionStoreError('EXECUTION_STORE_IO_OR_DATA_ERROR') from None
        except (OSError, ValueError, TypeError, OverflowError, KeyError, RecursionError):
            raise ExecutionStoreError('EXECUTION_STORE_IO_OR_DATA_ERROR') from None
        finally:
            if connection is not None:
                pending = sys.exc_info()[0] is not None
                cleanup_failed = False
                try:
                    if connection.in_transaction: connection.rollback()
                except (sqlite3.Error, OSError):
                    cleanup_failed = True
                finally:
                    try: connection.close()
                    except (sqlite3.Error, OSError): cleanup_failed = True
                if cleanup_failed and not pending:
                    raise ExecutionStoreError('EXECUTION_STORE_CLEANUP_FAILED') from None

    @guarded_writer('execution',ExecutionStoreError,ExecutionStoreBusy)
    def initialize(self):
        """Explicit bootstrap only. Existing files are verified, never replaced.

        Failed initial creation can leave an unusable DB. Do not delete/recreate
        automatically: an operator must investigate it outside this API.
        """
        try:
            self._paths()
            existing = self.path.exists()
        except (OSError, ValueError):
            raise ExecutionStoreError('EXECUTION_STORE_INITIALIZATION_FAILED') from None
        if existing: return self.verify_integrity()
        try:
            descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(descriptor)
        except FileExistsError:
            raise ExecutionStoreConflict('EXECUTION_STORE_INITIALIZATION_RACE') from None
        except (OSError, ValueError):
            raise ExecutionStoreError('EXECUTION_STORE_INITIALIZATION_FAILED') from None
        with self._connection(write=True, initializing=True) as db:
            for sql in _SCHEMA: db.execute(sql)
            db.execute('INSERT INTO store_metadata VALUES (1,1,?,?)', (_NAMESPACE, uuid.uuid4().hex))
            self._verify(db)
        return self.verify_integrity()

    def _append_event(self, db, logical_id, event, previous):
        validate_store(self,'execution',ExecutionStoreError)
        require_writer(self.directory,'execution',ExecutionStoreError)
        raw = canonical(asdict(event))
        checksum = _sha(canonical({'event':raw,'previous_sha256':previous}))
        db.execute('INSERT INTO execution_events VALUES (?,?,?,?,?)',
                   (logical_id,event.revision,raw,previous,checksum))
        return checksum

    def _verify(self, db):
        _need(db.execute('PRAGMA integrity_check').fetchall() == [('ok',)])
        _need(not db.execute('PRAGMA foreign_key_check').fetchall())
        actual = {row[0] for row in db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL")}
        _need(actual == set(_SCHEMA), 'EXECUTION_STORE_SCHEMA_INVALID')
        metadata = db.execute('SELECT * FROM store_metadata').fetchall()
        _need(len(metadata)==1 and metadata[0][:3] == (1,1,_NAMESPACE)
              and type(metadata[0][3]) is str and len(metadata[0][3])==32)
        for row in db.execute('SELECT * FROM executions').fetchall(): self._load(db,row)

    def _load(self, db, row):
        logical,online,attempt,binding,amount,maximum,revision,state,consumed,snapshot = row
        _need(type(snapshot) is str and len(snapshot.encode())<=1048576)
        restored = OnlineExecutionContract.from_json(snapshot)
        _need(restored.to_json() == snapshot)
        item = restored
        _need((logical,online,attempt,binding,amount,maximum,revision,state,consumed) == (
            item.binding.logical_job_id,item.binding.online_job_id,item.binding.submission_attempt_id,
            canonical(asdict(item.binding)),item.binding.reservation_amount,item.binding.approved_max_cost,
            item.revision,item.state.value,item.attempt_consumed))
        rows = db.execute('SELECT revision,event_json,previous_sha256,sha256 FROM execution_events WHERE logical_job_id=? ORDER BY revision', (logical,)).fetchall()
        _need(len(rows)==item.revision)
        previous = ''
        consumed_event = None
        for event, entry in zip(item.events,rows):
            raw = canonical(asdict(event))
            checksum = _sha(canonical({'event':raw,'previous_sha256':previous}))
            _need(entry == (event.revision,raw,previous,checksum))
            if event.state is ExecutionState.ATTEMPT_CONSUMED: consumed_event=(event.revision,checksum)
            previous=checksum
        consumption = db.execute('SELECT * FROM attempt_consumptions WHERE logical_job_id=?',(logical,)).fetchall()
        if consumed_event:
            _need(consumption == [(logical,online,attempt,consumed_event[0],_sha(binding),consumed_event[1])])
        else: _need(not consumption and item.attempt_consumed is not True)
        # Retain JSON recovery guard on public reads. Only consume_attempt uses
        # an internal reconstruction after this DB transaction proved currentness.
        return restored

    def _get(self, db, logical_job_id):
        identifier(logical_job_id)
        row = db.execute('SELECT * FROM executions WHERE logical_job_id=?',(logical_job_id,)).fetchone()
        _need(row is not None,'EXECUTION_STORE_NOT_FOUND')
        return self._load(db,row)

    @guarded_writer('execution',ExecutionStoreError,ExecutionStoreBusy)
    def register(self, contract):
        """Register an explicit new, unconsumed local contract history.

        Not an automatic restart/resume API. Imported JSON and consumed histories
        are rejected. Caller assertions are not evidence of external approvals.
        """
        _need(type(contract) is OnlineExecutionContract and not contract.recovery_required
              and contract.attempt_consumed is False
              and contract.state in (ExecutionState.PREPARED,ExecutionState.RESERVED,ExecutionState.SUBMISSION_INTENT)
              and all(event.attempt_consumed is False for event in contract.events),
              'EXECUTION_STORE_REGISTRATION_DENIED')
        raw = contract.to_json()
        OnlineExecutionContract.from_json(raw)  # Revalidate even a forged dataclass.
        binding = contract.binding
        with self._connection(write=True) as db:
            row = db.execute('SELECT * FROM executions WHERE logical_job_id=?',(binding.logical_job_id,)).fetchone()
            if row:
                old = self._load(db,row)
                if old.to_json()!=raw: raise ExecutionStoreConflict('EXECUTION_STORE_BINDING_CONFLICT')
                return StoreResult(old,False)
            db.execute('INSERT INTO executions VALUES (?,?,?,?,?,?,?,?,?,?)',(
                binding.logical_job_id,binding.online_job_id,binding.submission_attempt_id,
                canonical(asdict(binding)),binding.reservation_amount,binding.approved_max_cost,
                contract.revision,contract.state.value,0,raw))
            previous=''
            for event in contract.events: previous=self._append_event(db,binding.logical_job_id,event,previous)
            result=self._get(db,binding.logical_job_id)
        return StoreResult(result,True)

    def get(self, logical_job_id):
        with self._connection() as db: return self._get(db,logical_job_id)

    def history(self, logical_job_id):
        return self.get(logical_job_id).events

    @guarded_writer('execution',ExecutionStoreError,ExecutionStoreBusy)
    def consume_attempt(self, logical_job_id, *, expected_revision, scope, submission_attempt_id):
        """Atomic single-use bookkeeping only; never an external submit grant."""
        with self._connection(write=True) as db:
            restored = self._get(db,logical_job_id)
            if (type(expected_revision) is not int or expected_revision!=restored.revision
                    or type(scope) is not ExecutionBinding or scope!=restored.binding
                    or submission_attempt_id!=restored.binding.submission_attempt_id
                    or restored.attempt_consumed is not False
                    or restored.state is not ExecutionState.SUBMISSION_INTENT):
                raise ExecutionStoreConflict('EXECUTION_STORE_CONSUMPTION_CONFLICT')
            # This narrow internal reconstruction is not exposed as an import
            # API. It follows current schema, history, snapshot and consume checks
            # under BEGIN IMMEDIATE, not a caller-provided recovery flag.
            current=OnlineExecutionContract(restored.binding,restored.events)
            candidate=current.consume_attempt(expected_revision=expected_revision,scope=scope,
                                               submission_attempt_id=submission_attempt_id)
            assert_successor(current,candidate)
            _need(candidate.state is ExecutionState.ATTEMPT_CONSUMED)
            cursor=db.execute('UPDATE executions SET revision=?,state=?,consumed=1,snapshot=? WHERE logical_job_id=? AND revision=? AND state=? AND consumed=0 AND binding_json=? AND submission_attempt_id=?',(
                candidate.revision,candidate.state.value,candidate.to_json(),logical_job_id,
                expected_revision,'submission_intent',canonical(asdict(scope)),submission_attempt_id))
            if cursor.rowcount!=1: raise ExecutionStoreConflict('EXECUTION_STORE_CAS_CONFLICT')
            previous=db.execute('SELECT sha256 FROM execution_events WHERE logical_job_id=? AND revision=?',
                                (logical_job_id,expected_revision)).fetchone()[0]
            event_raw=canonical(asdict(candidate.events[-1]))
            event_sha=_sha(canonical({'event':event_raw,'previous_sha256':previous}))
            db.execute('INSERT INTO attempt_consumptions VALUES (?,?,?,?,?,?)',(
                logical_job_id,scope.online_job_id,submission_attempt_id,candidate.revision,
                _sha(canonical(asdict(scope))),event_sha))
            self._append_event(db,logical_job_id,candidate.events[-1],previous)
            result=self._get(db,logical_job_id)
            _need(result.to_json()==candidate.to_json())
        return StoreResult(result,True)

    def verify_integrity(self):
        with self._connection() as db:
            return IntegrityResult(True,db.execute('SELECT COUNT(*) FROM executions').fetchone()[0],
                db.execute('SELECT COUNT(*) FROM attempt_consumptions').fetchone()[0],
                sqlite3.sqlite_version,db.execute('PRAGMA journal_mode').fetchone()[0],
                db.execute('PRAGMA synchronous').fetchone()[0])
