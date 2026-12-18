"""Local online execution records only; no external execution.

Register accepts prepared revision 1 only. Other states are record-model claims,
not proof of a remote event. An unknown submission can only be acknowledged or
sent to manual review, never reset/resubmitted. Failed/reviewed/registered records
are terminal in this first version.

The caller supplies an existing trusted local directory. Hash chains detect
inconsistent records, not hostile rewriting/rollback or authentic user consent.
The plan id is an opaque Runner reference, not recomputed from an approval here.
"""
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields, replace
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile

from app.flow.online_approval import canonical, identifier, parse_json
from app.flow.online_runner import OnlinePlan
from app.flow.state_store import file_lock, StoreBusy
from app.flow.online_execution_barrier import guarded_writer, require_writer, inner_lock_scope, validate_store, validate_append_only


class RunStoreError(ValueError):
    pass


class RunConflict(RunStoreError):
    pass


class RunTransitionError(RunStoreError):
    pass


_EDGES = {
    'prepared': frozenset(('submitted_unknown', 'failed')),
    'submitted_unknown': frozenset(('submitted_confirmed', 'manual_review_required')),
    'submitted_confirmed': frozenset(('completed', 'failed', 'manual_review_required')),
    'completed': frozenset(('registration_pending', 'manual_review_required')),
    'registration_pending': frozenset(('registered', 'manual_review_required')),
    'registered': frozenset(), 'failed': frozenset(), 'manual_review_required': frozenset(),
}
_MAX_BYTES = 1048576


@dataclass(frozen=True)
class OnlineRunRecord:
    plan_id: str
    job_id: str
    plan: OnlinePlan
    approval_id: str
    expected_revision: int  # Approval revision, immutable throughout this record.
    state: str = 'prepared'
    revision: int = 1  # Local record CAS revision; independent of approval revision.
    schema_version: int = 1

    def __post_init__(self):
        try:
            if (type(self.plan_id) is not str or re.fullmatch(r'online_plan_[a-f0-9]{64}', self.plan_id) is None
                    or type(self.schema_version) is not int or self.schema_version != 1
                    or type(self.state) is not str or self.state not in _EDGES
                    or type(self.expected_revision) is not int or self.expected_revision < 1
                    or type(self.revision) is not int or self.revision < 1 or type(self.plan) is not OnlinePlan):
                raise ValueError()
            identifier(self.job_id)
            identifier(self.approval_id)
            # Revalidate the immutable nested plan using its existing public API.
            replace(self.plan)
        except (TypeError, ValueError):
            raise RunStoreError('ONLINE_RUN_RECORD_INVALID') from None

    def move(self, state):
        if type(state) is not str or state not in _EDGES[self.state]:
            raise RunTransitionError('ONLINE_RUN_TRANSITION_DENIED')
        return replace(self, state=state, revision=self.revision + 1)

    def to_dict(self):
        data = asdict(self)
        data['plan']['actions'] = list(data['plan']['actions'])
        return data

    def to_json(self):
        return canonical(self.to_dict())

    @classmethod
    def from_dict(cls, data):
        try:
            if type(data) is not dict or set(data) != {f.name for f in fields(cls)}:
                raise ValueError()
            plan = data['plan']
            if (type(plan) is not dict or set(plan) != {f.name for f in fields(OnlinePlan)}
                    or type(plan['actions']) is not list):
                raise ValueError()
            plan = OnlinePlan(**{**plan, 'actions': tuple(plan['actions'])})
            return cls(**{**data, 'plan': plan})
        except (ValueError, TypeError, KeyError, RecursionError):
            raise RunStoreError('ONLINE_RUN_RECORD_INVALID') from None

    @classmethod
    def from_json(cls, raw):
        try:
            return cls.from_dict(parse_json(raw))
        except (ValueError, TypeError, RecursionError):
            raise RunStoreError('ONLINE_RUN_RECORD_INVALID') from None


class OnlineRunStore:
    def __init__(self, directory):
        try:
            self.directory = Path(directory)
            self.path = self.directory / 'online_runs.json'
            self.lock_path = self.directory / 'store.lock'
            self._validate_paths()
        except (OSError, ValueError, TypeError):
            raise RunStoreError('ONLINE_RUN_PATH_INVALID') from None

    def _validate_paths(self, extra=None):
        root = self.directory
        if (not root.is_absolute() or '..' in root.parts or str(root).startswith(('\\\\', '//'))
                or root == Path(root.anchor) or not root.is_dir()):
            raise RunStoreError('ONLINE_RUN_PATH_INVALID')
        if os.name == 'nt':
            import ctypes
            if ctypes.windll.kernel32.GetDriveTypeW(str(root.anchor)) == 4:
                raise RunStoreError('ONLINE_RUN_PATH_INVALID')
        targets = [self.path, self.lock_path, root / 'locks']
        if extra is not None:
            targets.append(extra)
        for target in targets:
            if not target.is_relative_to(root):
                raise RunStoreError('ONLINE_RUN_PATH_INVALID')
            for part in (*reversed(target.parents), target):
                if part.is_symlink():
                    raise RunStoreError('ONLINE_RUN_PATH_INVALID')
                if part.exists():
                    info = part.stat()
                    if getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        raise RunStoreError('ONLINE_RUN_PATH_INVALID')
                    if part == target:
                        if target == root / 'locks':
                            valid = part.is_dir()
                        else:
                            valid = stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                        if not valid:
                            raise RunStoreError('ONLINE_RUN_PATH_INVALID')
        if root.resolve() != root:
            raise RunStoreError('ONLINE_RUN_PATH_INVALID')

    def _prepare_lock_path(self, path):
        # On Windows, resolving a missing file while its parent is concurrently
        # created can return an extended-prefix path. Give the shared lock helper
        # an existing, validated file instead. Never truncate/delete a lock or
        # write its initial byte here: native file_lock still owns initialization.
        self._validate_paths(path)
        if path.parent != self.directory:
            path.parent.mkdir(exist_ok=True)
        self._validate_paths(path)
        with path.open('a+b', buffering=0):
            pass
        self._validate_paths(path)

    @contextmanager
    def session_lock(self, job_id):
        """Exclusive process-safe session ownership, separate from job updates.

        The owner retains this context until its runtime is fully closed. Neither
        acquiring this lock nor job_lock alone changes any persisted run state.
        """
        try:
            identifier(job_id)
            path = self.directory / 'locks' / ('session_' + hashlib.sha256(job_id.encode()).hexdigest() + '.lock')
            self._prepare_lock_path(path)
            with file_lock(path, root=self.directory):
                self._validate_paths(path)
                yield
        except (StoreBusy, RunStoreError):
            raise
        except (OSError, ValueError, TypeError):
            raise RunStoreError('ONLINE_RUN_SESSION_LOCK_FAILED') from None

    @contextmanager
    def job_lock(self, job_id):
        """Non-reentrant per-job lock; register/transition acquire it internally."""
        try:
            identifier(job_id)
            path = self.directory / 'locks' / (hashlib.sha256(job_id.encode()).hexdigest() + '.lock')
            self._prepare_lock_path(path)
            with file_lock(path, root=self.directory), inner_lock_scope():
                self._validate_paths(path)
                yield
        except (StoreBusy, RunStoreError):
            raise
        except (OSError, ValueError, TypeError):
            raise RunStoreError('ONLINE_RUN_LOCK_FAILED') from None

    def _read(self):
        if not self.path.exists():
            return {'schema_version': 1, 'records': {}}
        with self.path.open('rb') as stream:
            raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise RunStoreError('ONLINE_RUN_STORE_CORRUPT')
        data = parse_json(raw.decode('utf-8'))
        if (type(data) is not dict or set(data) != {'schema_version', 'records'}
                or type(data['schema_version']) is not int or data['schema_version'] != 1
                or type(data['records']) is not dict):
            raise RunStoreError('ONLINE_RUN_STORE_CORRUPT')
        plans = set()
        for key, rows in data['records'].items():
            identifier(key)
            if type(rows) is not list or not rows:
                raise RunStoreError('ONLINE_RUN_STORE_CORRUPT')
            previous_hash, previous_record = '', None
            for revision, row in enumerate(rows, 1):
                if type(row) is not dict or set(row) != {'record', 'previous_sha256', 'sha256'}:
                    raise RunStoreError('ONLINE_RUN_STORE_CORRUPT')
                item = OnlineRunRecord.from_dict(row['record'])
                expected_hash = hashlib.sha256(canonical({'record': row['record'], 'previous_sha256': previous_hash}).encode()).hexdigest()
                if (row['previous_sha256'] != previous_hash or row['sha256'] != expected_hash
                        or item.job_id != key or item.revision != revision):
                    raise RunStoreError('ONLINE_RUN_STORE_CORRUPT')
                if previous_record is None:
                    if item.state != 'prepared' or item.plan_id in plans:
                        raise RunStoreError('ONLINE_RUN_STORE_CORRUPT')
                    plans.add(item.plan_id)
                elif (item.state not in _EDGES[previous_record.state]
                      or replace(previous_record, state=item.state, revision=item.revision) != item):
                    raise RunStoreError('ONLINE_RUN_STORE_CORRUPT')
                previous_hash, previous_record = expected_hash, item
        return data

    def _write(self, data):
        validate_store(self,'run',RunStoreError)
        require_writer(self.directory,'run',RunStoreError)
        if self.path.exists(): validate_append_only(self._read(),data,RunStoreError)
        raw = canonical(data).encode('utf-8')
        if len(raw) > _MAX_BYTES:
            raise RunStoreError('ONLINE_RUN_STORE_FULL')
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.directory, suffix='.tmp', delete=False) as stream:
                temporary = Path(stream.name)
                if stream.write(raw) != len(raw):
                    raise OSError('short write')
                stream.flush()
                os.fsync(stream.fileno())
            self._validate_paths()
            os.replace(temporary, self.path)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()

    def _transaction(self, callback):
        try:
            self._prepare_lock_path(self.lock_path)
            with file_lock(self.lock_path, root=self.directory), inner_lock_scope():
                self._validate_paths()
                return callback(self._read())
        except (StoreBusy, RunStoreError):
            raise
        except (OSError, ValueError, TypeError, UnicodeError, RecursionError):
            raise RunStoreError('ONLINE_RUN_STORE_INVALID_OR_IO_FAILED') from None

    @staticmethod
    def _append(data, record):
        rows = data['records'].setdefault(record.job_id, [])
        payload = {'record': record.to_dict(), 'previous_sha256': rows[-1]['sha256'] if rows else ''}
        rows.append({**payload, 'sha256': hashlib.sha256(canonical(payload).encode()).hexdigest()})

    @guarded_writer('run',RunStoreError,StoreBusy)
    def register(self, record, *, reuse_prepared=False):
        """Register once; optionally reuse an EXACT prepared revision-1 record.

        The opt-in path checks existing identity under the job/ledger locks and
        re-reads the committed record while still holding the job lock. Default
        duplicate rejection is unchanged. Never reset or advance an existing run.
        """
        if type(reuse_prepared) is not bool:
            raise RunStoreError('ONLINE_RUN_RECORD_INVALID')
        if type(record) is not OnlineRunRecord:
            raise RunStoreError('ONLINE_RUN_RECORD_INVALID')
        if record.state != 'prepared':
            raise RunTransitionError('ONLINE_RUN_INITIAL_STATE_DENIED')
        if record.revision != 1:
            raise RunConflict('ONLINE_RUN_REVISION_MISMATCH')
        def add(data):
            if record.job_id in data['records']:
                existing = OnlineRunRecord.from_dict(data['records'][record.job_id][-1]['record'])
                if reuse_prepared and existing == record:
                    return existing
                raise RunConflict('ONLINE_RUN_JOB_EXISTS')
            if any(rows[0]['record']['plan_id'] == record.plan_id for rows in data['records'].values()):
                raise RunConflict('ONLINE_RUN_PLAN_EXISTS')
            self._append(data, record)
            self._write(data)
            return record
        with self.job_lock(record.job_id):
            saved = self._transaction(add)
            if reuse_prepared:
                saved = self.get(record.job_id)
                if saved != record:
                    raise RunConflict('ONLINE_RUN_READBACK_MISMATCH')
            return saved

    def get(self, job_id):
        def read(data):
            identifier(job_id)
            rows = data['records'].get(job_id)
            if not rows:
                raise RunStoreError('ONLINE_RUN_NOT_FOUND')
            return OnlineRunRecord.from_dict(rows[-1]['record'])
        return self._transaction(read)

    @guarded_writer('run',RunStoreError,StoreBusy)
    def transition(self, job_id, state, *, expected_record_revision):
        def change(data):
            rows = data['records'].get(job_id)
            if not rows:
                raise RunStoreError('ONLINE_RUN_NOT_FOUND')
            current = OnlineRunRecord.from_dict(rows[-1]['record'])
            if type(expected_record_revision) is not int or expected_record_revision != current.revision:
                raise RunConflict('ONLINE_RUN_REVISION_MISMATCH')
            updated = current.move(state)
            self._append(data, updated)
            self._write(data)
            return updated
        with self.job_lock(job_id):
            return self._transaction(change)
