"""Explicit-root immutable artifact storage; no JOBS_ROOT or adapter wiring.

Artifacts are staged beside their destinations, fsynced, and published by a
non-overwriting hard link. A root-scoped native lock serializes cooperating
writers. A process crash between file and manifest leaves an orphan; load fails
closed and an identical publish can finish it. This is not a cross-file atomic
transaction, nor a defense against a privileged process replacing directories.
"""

from collections.abc import Mapping
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import stat
import tempfile
from types import MappingProxyType

from app.flow.artifacts import Artifact, ArtifactError, MAX_DOCUMENT_BYTES, identifier, relative_path
from app.flow.state_store import file_lock, StoreBusy


class ArtifactStoreError(RuntimeError):
    """Missing, incomplete, corrupt, or unpublishable artifact."""


class ArtifactConflict(ArtifactStoreError):
    """Busy store or an immutable destination already claimed by other content."""


def _is_link(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def _check_components(path):
    for component in (*reversed(path.parents), path):
        if _is_link(component): raise ArtifactError('ARTIFACT_LINK_OR_REPARSE_POINT')
    if path.resolve() != path: raise ArtifactError('ARTIFACT_PATH_ALIAS')
    return path


def _absolute_local(value):
    path = Path(value)
    if (not path.is_absolute() or '..' in path.parts or str(path).startswith(('\\\\', '//'))
            or any(':' in part for part in path.parts[1:])):
        raise ArtifactError('ARTIFACT_ROOT_REQUIRES_ABSOLUTE_LOCAL_PATH')
    if os.name == 'nt':
        import ctypes
        # A mapped network drive is not an approved local Sandbox root either.
        if ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) != 3:
            raise ArtifactError('ARTIFACT_ROOT_REQUIRES_FIXED_LOCAL_DRIVE')
    return _check_components(path)


class ArtifactStore:
    def __init__(self, *, project_root, roots, sandbox_roots=None):
        project = _absolute_local(project_root)
        if not project.is_dir(): raise ArtifactError('PROJECT_ROOT_NOT_FOUND')
        sandbox_roots = {} if sandbox_roots is None else sandbox_roots
        if not isinstance(roots, Mapping) or not isinstance(sandbox_roots, Mapping):
            raise ArtifactError('ARTIFACT_ROOTS_REQUIRE_MAPPING')
        approved = {}
        for local_only, supplied in ((False, roots), (True, sandbox_roots)):
            for root_id, value in supplied.items():
                identifier(root_id)
                path = _absolute_local(value)
                if root_id in approved or not path.is_dir(): raise ArtifactError('INVALID_ARTIFACT_ROOT')
                if not local_only and not path.is_relative_to(project):
                    raise ArtifactError('ARTIFACT_ROOT_OUTSIDE_PROJECT')
                for other in approved.values():
                    if path.is_relative_to(other) or other.is_relative_to(path):
                        raise ArtifactError('OVERLAPPING_ARTIFACT_ROOTS')
                approved[root_id] = path
        self.roots = MappingProxyType(approved)

    def _root(self, root_id):
        identifier(root_id)
        if root_id not in self.roots: raise ArtifactError('UNAPPROVED_ARTIFACT_ROOT')
        return _check_components(self.roots[root_id])

    def resolve(self, root_id, path):
        relative_path(path)
        root = self._root(root_id)
        target = root.joinpath(*path.split('/'))
        _check_components(target)
        if target == root or not target.is_relative_to(root): raise ArtifactError('ARTIFACT_PATH_ESCAPE')
        return target

    def manifest_path(self, root_id, path):
        relative_path(path)
        # Windows file names are case insensitive: aliases must share a manifest.
        key = hashlib.sha256(os.path.normcase(path).encode('utf-8')).hexdigest()
        return _check_components(self._root(root_id) / '.artifacts' / 'manifests' / (key + '.json'))

    def _mkdir_parents(self, path, root_id):
        root = self._root(root_id)
        for part in path.parent.relative_to(root).parts:
            root /= part
            _check_components(root)
            root.mkdir(exist_ok=True)
            _check_components(root)

    @contextmanager
    def _locked(self, root_id):
        root = self._root(root_id)
        lock = _check_components(root / '.artifacts' / 'store.lock')
        self._mkdir_parents(lock, root_id)
        try:
            with file_lock(lock, root=root): yield
        except StoreBusy as error:
            raise ArtifactConflict('ARTIFACT_STORE_BUSY') from error

    def verify(self, artifact):
        if not isinstance(artifact, Artifact): raise ArtifactError('ARTIFACT_REQUIRED')
        path = self.resolve(artifact.root_id, artifact.relative_path)
        try:
            with path.open('rb') as stream:
                info = os.fstat(stream.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_size != artifact.size_bytes
                        or info.st_nlink != 1):
                    raise ArtifactStoreError('ARTIFACT_SIZE_OR_FILE_TYPE_MISMATCH')
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
                if digest != artifact.sha256: raise ArtifactStoreError('ARTIFACT_SHA256_MISMATCH')
            self.resolve(artifact.root_id, artifact.relative_path)
            return path
        except OSError as error:
            raise ArtifactStoreError('ARTIFACT_FILE_UNAVAILABLE') from error

    def _read_manifest(self, root_id, path):
        manifest = self.manifest_path(root_id, path)
        try:
            with manifest.open('rb') as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise ArtifactStoreError('MANIFEST_NOT_REGULAR_FILE')
                raw = stream.read(MAX_DOCUMENT_BYTES + 1)
            artifact = Artifact.from_json(raw)
            if (artifact.root_id, artifact.relative_path) != (root_id, path):
                raise ArtifactStoreError('MANIFEST_LOCATION_MISMATCH')
            return artifact
        except (OSError, ArtifactError) as error:
            raise ArtifactStoreError('INVALID_OR_MISSING_MANIFEST') from error

    def load(self, root_id, path):
        self.resolve(root_id, path)
        try:
            with self._locked(root_id):
                artifact = self._read_manifest(root_id, path)
                self.verify(artifact)
                return artifact
        except OSError as error:
            raise ArtifactStoreError('ARTIFACT_LOAD_FAILED') from error

    def _publish_bytes(self, path, raw, root_id):
        self._mkdir_parents(path, root_id)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.artifact-', suffix='.tmp', delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            _check_components(path)
            os.link(temporary, path)  # Never replaces an existing file.
        finally:
            if temporary is not None: temporary.unlink(missing_ok=True)

    def publish(self, artifact, data):
        if not isinstance(artifact, Artifact) or not isinstance(data, bytes):
            raise ArtifactError('ARTIFACT_AND_BYTES_REQUIRED')
        if len(data) != artifact.size_bytes or hashlib.sha256(data).hexdigest() != artifact.sha256:
            raise ArtifactStoreError('ARTIFACT_INPUT_INTEGRITY_MISMATCH')
        path = self.resolve(artifact.root_id, artifact.relative_path)
        manifest = self.manifest_path(artifact.root_id, artifact.relative_path)
        try:
            with self._locked(artifact.root_id):
                if manifest.exists():
                    existing = self._read_manifest(artifact.root_id, artifact.relative_path)
                    if existing != artifact: raise ArtifactConflict('IMMUTABLE_MANIFEST_CONFLICT')
                    return self.verify(existing)
                # Reject reuse of one identity for another location.
                if manifest.parent.exists():
                    for other in manifest.parent.glob('*.json'):
                        _check_components(other)
                        with other.open('rb') as stream:
                            claimed = Artifact.from_json(stream.read(MAX_DOCUMENT_BYTES + 1))
                        if claimed.artifact_id == artifact.artifact_id:
                            raise ArtifactConflict('ARTIFACT_ID_ALREADY_CLAIMED')
                created = False
                try:
                    if path.exists():
                        self.verify(artifact)
                    else:
                        self._publish_bytes(path, data, artifact.root_id)
                        created = True
                    self.verify(artifact)
                    self._publish_bytes(manifest, artifact.to_json().encode('utf-8'), artifact.root_id)
                    return path
                except Exception:
                    if created and not manifest.exists():
                        # Preserve pre-existing files and already committed pairs.
                        self.resolve(artifact.root_id, artifact.relative_path)
                        if path.exists() and path.read_bytes() == data: path.unlink()
                    raise
        except FileExistsError as error:
            raise ArtifactConflict('ARTIFACT_PUBLICATION_CONFLICT') from error
        except OSError as error:
            raise ArtifactStoreError('ARTIFACT_PUBLICATION_FAILED') from error
