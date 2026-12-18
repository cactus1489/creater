"""Local revisioned approval history with atomic replacement and integrity chain.

Unkeyed hashes detect inconsistent/corrupt records, not malicious rewriting,
rollback, or human consent. Protect this directory at the OS trust boundary.
No default paths, approval issuance UI, network, or automatic retries.
"""
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import stat
import tempfile

from app.flow.online_approval import OnlineApproval, canonical, identifier, parse_json
from app.flow.state_store import file_lock, StoreBusy
from app.flow.online_execution_barrier import guarded_writer, require_writer, inner_lock_scope, validate_store, validate_append_only


class ApprovalStoreError(ValueError):
    pass


class ApprovalConflict(ApprovalStoreError):
    pass


class OnlineApprovalStore:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.path = self.directory / 'approvals.json'
        self.lock_path = self.directory / 'approvals.lock'
        self._validate_paths()

    def _validate_paths(self):
        root = self.directory
        if (not root.is_absolute() or '..' in root.parts or str(root).startswith(('\\\\', '//'))
                or not root.is_dir() or root == Path(root.anchor)):
            raise ApprovalStoreError('ONLINE_STORE_PATH_INVALID')
        if os.name == 'nt':
            import ctypes
            if ctypes.windll.kernel32.GetDriveTypeW(str(root.anchor)) == 4:
                raise ApprovalStoreError('ONLINE_STORE_PATH_INVALID')
        for target in (self.path, self.lock_path):
            for part in (*reversed(target.parents), target):
                if part.is_symlink():
                    raise ApprovalStoreError('ONLINE_STORE_PATH_INVALID')
                if part.exists():
                    info = part.stat()
                    if (getattr(info,'st_file_attributes',0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                            or (part == target and (not part.is_file() or info.st_nlink != 1))):
                        raise ApprovalStoreError('ONLINE_STORE_PATH_INVALID')
        if root.resolve() != root:
            raise ApprovalStoreError('ONLINE_STORE_PATH_INVALID')

    def _read(self):
        if not self.path.exists():
            return {'schema_version':1, 'records':{}}
        if self.path.stat().st_size > 1048576:
            raise ApprovalStoreError('ONLINE_STORE_CORRUPT')
        data = parse_json(self.path.read_text(encoding='utf-8'))
        if (type(data) is not dict or set(data) != {'schema_version','records'}
                or type(data['schema_version']) is not int or data['schema_version'] != 1
                or type(data['records']) is not dict):
            raise ApprovalStoreError('ONLINE_STORE_CORRUPT')
        for key, rows in data['records'].items():
            identifier(key)
            if type(rows) is not list or not rows:
                raise ApprovalStoreError('ONLINE_STORE_CORRUPT')
            previous = ''
            revoked = False
            for revision, row in enumerate(rows,1):
                if type(row) is not dict or set(row) != {'approval','previous_sha256','sha256'}:
                    raise ApprovalStoreError('ONLINE_STORE_CORRUPT')
                item = OnlineApproval.from_dict(row['approval'])
                expected = hashlib.sha256(canonical({'approval':row['approval'], 'previous_sha256':previous}).encode()).hexdigest()
                if (item.approval_id != key or item.revision != revision or row['previous_sha256'] != previous
                        or row['sha256'] != expected or (revoked and not item.revoked)):
                    raise ApprovalStoreError('ONLINE_STORE_CORRUPT')
                previous, revoked = expected, item.revoked
        return data

    def _write(self, data):
        validate_store(self,'approval',ApprovalStoreError)
        require_writer(self.directory,'approval',ApprovalStoreError)
        if self.path.exists(): validate_append_only(self._read(),data,ApprovalStoreError)
        raw = canonical(data).encode('utf-8')
        if len(raw) > 1048576:
            raise ApprovalStoreError('ONLINE_STORE_FULL')
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.directory, suffix='.tmp', delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            self._validate_paths()
            os.replace(temporary,self.path)
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()

    def _transaction(self, callback):
        try:
            self._validate_paths()
            with file_lock(self.lock_path, root=self.directory), inner_lock_scope():
                self._validate_paths()
                return callback(self._read())
        except (StoreBusy, ApprovalStoreError):
            raise
        except (OSError, ValueError, TypeError, UnicodeError, RecursionError):
            raise ApprovalStoreError('ONLINE_STORE_INVALID_OR_IO_FAILED') from None

    def load(self, approval_id, *, revision=None):
        def read(data):
            identifier(approval_id)
            rows = data['records'].get(approval_id)
            if not rows:
                raise ApprovalStoreError('ONLINE_APPROVAL_NOT_FOUND')
            item = OnlineApproval.from_dict(rows[-1]['approval'])
            if revision is not None and (type(revision) is not int or revision != item.revision):
                raise ApprovalConflict('ONLINE_REVISION_MISMATCH')
            return item
        return self._transaction(read)

    def _append(self, data, approval, expected_revision):
        if type(approval) is not OnlineApproval or type(expected_revision) is not int or expected_revision < 0:
            raise ApprovalStoreError('ONLINE_APPROVAL_INVALID')
        rows = data['records'].get(approval.approval_id,[])
        if len(rows) != expected_revision or approval.revision != expected_revision + 1:
            raise ApprovalConflict('ONLINE_REVISION_MISMATCH')
        if rows and rows[-1]['approval']['revoked'] and not approval.revoked:
            raise ApprovalConflict('ONLINE_APPROVAL_REVOKED')
        payload = {'approval':approval.to_dict(), 'previous_sha256':rows[-1]['sha256'] if rows else ''}
        rows.append({**payload,'sha256':hashlib.sha256(canonical(payload).encode()).hexdigest()})
        data['records'][approval.approval_id] = rows
        self._write(data)
        return approval

    @guarded_writer('approval',ApprovalStoreError,StoreBusy)
    def save(self, approval, *, expected_revision):
        return self._transaction(lambda data: self._append(data,approval,expected_revision))

    @guarded_writer('approval',ApprovalStoreError,StoreBusy)
    def revoke(self, approval_id, *, expected_revision):
        def change(data):
            identifier(approval_id)
            rows = data['records'].get(approval_id)
            if not rows:
                raise ApprovalStoreError('ONLINE_APPROVAL_NOT_FOUND')
            latest = OnlineApproval.from_dict(rows[-1]['approval'])
            return self._append(data,replace(latest,revoked=True,revision=latest.revision+1),expected_revision)
        return self._transaction(change)
