"""Register completed offline files without calling adapters or changing them.

Evidence is supplied by the caller after download success. It is checked, not
obtained from a browser, ledger, user profile, or network. No file discovery or
implicit storage roots are used. Job identity is caller context: legacy result
files do not themselves carry a local job_id.

Only registration may be retried. Busy and immutable conflicts are distinct;
no automatic retries, submissions, downloads, or success-on-error are provided.
"""

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct

from app.flow.artifacts import Artifact, ArtifactError, identifier
from app.flow.artifact_store import ArtifactStore, ArtifactStoreError, ArtifactConflict
from app.flow.browser_port import RemoteOperation
from app.flow.offline_browser_port import FIXTURE_SHA256, FIXTURE_PNG, PROJECT_ID


class RegistrationError(RuntimeError):
    """Registration failed; this never means a new download should be attempted."""


class RegistrationEvidenceError(RegistrationError):
    """Missing, invalid, or inconsistent prior verification evidence."""


class RegistrationBusy(RegistrationError):
    """Root lock contention; the same registration may be retried later."""


class RegistrationConflict(RegistrationError):
    """Immutable manifest or identity conflict; do not blindly retry."""


@dataclass(frozen=True)
class RegistrationResult:
    artifact: Artifact
    path: Path
    registered: bool = True


_SHA = re.compile(r'[0-9a-f]{64}\Z')
_MAX_PNG = 32 * 1024 * 1024


def _require(condition):
    if not condition: raise RegistrationEvidenceError('REGISTRATION_EVIDENCE_MISMATCH')


def _digest(value):
    _require(isinstance(value, str) and _SHA.fullmatch(value) is not None)
    return value


def _id(value):
    try: return identifier(value)
    except ArtifactError: raise RegistrationEvidenceError('REGISTRATION_IDENTIFIER_INVALID') from None


def _location(store, root_id, result_path):
    if not isinstance(store, ArtifactStore): raise RegistrationError('ARTIFACT_STORE_REQUIRED')
    try:
        identifier(root_id)
        if root_id not in store.roots: raise RegistrationError('UNAPPROVED_REGISTRATION_ROOT')
        path = Path(result_path)
        if (not path.is_absolute() or '..' in path.parts
                or str(path).startswith(('\\\\', '//'))):
            raise RegistrationError('REGISTRATION_REQUIRES_ABSOLUTE_LOCAL_PATH')
        root = store.roots[root_id]
        relative = path.relative_to(root).as_posix()
        # Use the same case semantics as the store manifest key on Windows.
        relative = os.path.normcase(relative).replace('\\', '/')
        if store.resolve(root_id, relative) != path:
            raise RegistrationError('REGISTRATION_PATH_MISMATCH')
        return root, path, relative
    except (ValueError, TypeError, OSError):
        raise RegistrationError('REGISTRATION_PATH_INVALID') from None


def _artifact_id(producer, job_id, asset_id, operation_key, root_id, root, relative):
    # Include the physical approved root as well as its logical ID. Same root_id
    # mapped to a different directory in another store must not alias identity.
    identity = [1, producer, job_id, asset_id, operation_key, root_id,
                os.path.normcase(str(root)).replace('\\', '/'), relative]
    raw = json.dumps(identity, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return 'artifact_' + hashlib.sha256(raw).hexdigest()


def _same_file(stream, path):
    opened, current = os.fstat(stream.fileno()), path.stat()
    if (not stat.S_ISREG(opened.st_mode) or not stat.S_ISREG(current.st_mode)
            or opened.st_nlink != 1 or current.st_nlink != 1
            or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)):
        raise RegistrationError('REGISTRATION_FILE_REPLACED_OR_LINKED')
    return opened


def _register(*, store, root_id, result_path, job_id, asset_id, operation_key,
              producer, kind, media_type, expected_sha256, expected_size,
              metadata, verification, expected_bytes=None, expected_dimensions=None):
    for value in (job_id, asset_id, operation_key): _id(value)
    root, path, relative = _location(store, root_id, result_path)
    _digest(expected_sha256)
    _require(type(expected_size) is int and 0 < expected_size <= _MAX_PNG)
    try:
        artifact = Artifact(schema_version=1,
            artifact_id=_artifact_id(producer, job_id, asset_id, operation_key, root_id, root, relative),
            asset_id=asset_id, operation_key=operation_key, producer=producer, kind=kind,
            root_id=root_id, relative_path=relative, sha256=expected_sha256,
            size_bytes=expected_size, media_type=media_type,
            metadata={'job_id': job_id, **metadata}, verification=verification)
        # Keep the read handle open across registration. On Windows this also
        # prevents deletion/replacement while the store adopts the existing file.
        # Like ArtifactStore, this assumes cooperating writers, not hostile root
        # directory replacement by a privileged process.
        with path.open('rb') as stream:
            info = _same_file(stream, path)
            _require(info.st_size == expected_size)
            data = stream.read(expected_size + 1)
            _require(len(data) == expected_size and hashlib.sha256(data).hexdigest() == expected_sha256)
            if expected_bytes is not None: _require(data == expected_bytes)
            if expected_dimensions is not None:
                # Compare receipt dimensions to IHDR without pretending to rerun
                # the adapter's full FFmpeg decode validation.
                _require(len(data) >= 33 and data[:16] == b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR'
                         and struct.unpack('>II', data[16:24]) == expected_dimensions)
            store.resolve(root_id, relative)
            _same_file(stream, path)
            # Reuse the store's hash/size/link checks, lock, immutable manifest,
            # and publication. Never replace or remove a pre-existing result.
            store.verify(artifact)
            store.publish(artifact, data)
            store.resolve(root_id, relative)
            _same_file(stream, path)
        return RegistrationResult(artifact=artifact, path=path)
    except ArtifactConflict as error:
        if str(error) == 'ARTIFACT_STORE_BUSY':
            raise RegistrationBusy('REGISTRATION_STORE_BUSY') from None
        raise RegistrationConflict('REGISTRATION_IMMUTABLE_CONFLICT') from None
    except ArtifactError:
        raise RegistrationEvidenceError('REGISTRATION_DESCRIPTION_INVALID') from None
    except (ArtifactStoreError, OSError):
        raise RegistrationError('REGISTRATION_STORAGE_FAILED') from None


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result)
        result[key] = value
    return result


def register_fake_result(*, store, root_id, result_path, job_id, asset_id,
                         operation_key, expected_json):
    """Adopt exactly the bytes expected by FakeFlowAdapter, never reserialize."""
    _require(isinstance(expected_json, bytes) and 0 < len(expected_json) <= 1024 * 1024)
    try:
        document = json.loads(expected_json.decode('utf-8'), object_pairs_hook=_unique_pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(RegistrationEvidenceError('NONFINITE_FAKE_JSON')))
    except (ValueError, UnicodeError, RecursionError):
        raise RegistrationEvidenceError('INVALID_FAKE_JSON_EVIDENCE') from None
    _require(isinstance(document, dict) and set(document) == {
        'kind', 'not_media', 'asset_id', 'operation_key', 'outputs'})
    _require(document['kind'] == 'fake_flow_metadata_only' and document['not_media'] is True
             and document['asset_id'] == asset_id and document['operation_key'] == operation_key
             and type(document['outputs']) is int and document['outputs'] > 0)
    _, path, _ = _location(store, root_id, result_path)
    _require(path.suffix.lower() == '.json')
    return _register(store=store, root_id=root_id, result_path=result_path, job_id=job_id,
        asset_id=asset_id, operation_key=operation_key, producer='fake_flow_adapter',
        kind='fake_metadata', media_type='application/json',
        expected_sha256=hashlib.sha256(expected_json).hexdigest(), expected_size=len(expected_json),
        expected_bytes=expected_json, metadata={'not_media': True, 'outputs': document['outputs']},
        verification={'checks': ['expected_bytes', 'identity', 'sha256', 'size']})


def register_browser_result(*, store, root_id, result_path, job_id, asset_id,
                            operation_key, receipt):
    """Use a downloaded BrowserFlowAdapter.inspect() snapshot as evidence."""
    _require(isinstance(receipt, Mapping))
    _require(receipt.get('state') == 'downloaded' and receipt.get('manual_review_required') is False
             and receipt.get('operation_key') == operation_key and receipt.get('asset_id') == asset_id)
    remote_job_id = receipt.get('remote_job_id')
    # This is metadata, not an Artifact identifier or filesystem component.
    # Preserve BrowserFlowAdapter's nonempty-string remote ID contract.
    _require(isinstance(remote_job_id, str) and bool(remote_job_id))
    evidence = receipt.get('artifact')
    _require(isinstance(evidence, Mapping))
    required = {'path', 'sha256', 'size_bytes', 'width', 'height', 'media_type', 'decoded', 'offline'}
    _require(required <= evidence.keys())
    _require(evidence['decoded'] is True and evidence['offline'] is True and evidence['media_type'] == 'image/png')
    width, height, size = evidence['width'], evidence['height'], evidence['size_bytes']
    _require(type(width) is int and type(height) is int and width > 0 and height > 0
             and width * height <= 16_777_216 and type(size) is int and 0 < size <= _MAX_PNG)
    _digest(evidence['sha256'])
    _, path, _ = _location(store, root_id, result_path)
    _, receipt_path, _ = _location(store, root_id, evidence['path'])
    _require(path == receipt_path and path.suffix.lower() == '.png')
    return _register(store=store, root_id=root_id, result_path=path, job_id=job_id,
        asset_id=asset_id, operation_key=operation_key, producer='browser_flow_adapter',
        kind='synthetic_fixture', media_type='image/png', expected_sha256=evidence['sha256'],
        expected_size=size, metadata={'remote_job_id': remote_job_id, 'width': width, 'height': height},
        verification={'checks': ['receipt_identity', 'sha256', 'size', 'png_header_dimensions'],
                      'decoded': True, 'offline': True, 'evidence_source': 'browser_receipt'},
        expected_dimensions=(width, height))


def register_offline_result(*, store, root_id, result_path, job_id, asset_id,
                            operation_key, operation, fixture_sha256):
    """Use an explicitly supplied completed operation and the fixed fixture SHA."""
    _require(isinstance(operation, RemoteOperation))
    _require(operation.status == 'completed' and operation.operation_key == operation_key
             and operation.asset_id == asset_id and operation.project_id == PROJECT_ID)
    _require(isinstance(operation.remote_job_id, str)
             and re.fullmatch(r'offline_job_[a-f0-9]{32}', operation.remote_job_id) is not None)
    _require(asset_id == 'offline_asset_' + operation.remote_job_id.removeprefix('offline_job_'))
    _digest(operation.input_key)
    _require(fixture_sha256 == FIXTURE_SHA256)
    _, path, _ = _location(store, root_id, result_path)
    _require(path.suffix.lower() == '.png')
    return _register(store=store, root_id=root_id, result_path=result_path, job_id=job_id,
        asset_id=asset_id, operation_key=operation_key, producer='offline_browser_port',
        kind='synthetic_fixture', media_type='image/png', expected_sha256=FIXTURE_SHA256,
        expected_size=len(FIXTURE_PNG), metadata={'remote_job_id': operation.remote_job_id,
            'input_key': operation.input_key, 'project_id': operation.project_id},
        verification={'checks': ['completed_operation', 'fixed_fixture_sha256', 'size'], 'offline': True})
