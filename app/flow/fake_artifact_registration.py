"""Connect a completed Fake Job to registration without executing the engine.

The caller supplies a trusted completed Job snapshot and explicit storage roots.
Legacy backend/result records have no job_id: its association comes from that
Job, with input_key, operation, asset, and output count independently checked
against the backend. No name-based job inference or automatic root is used.

Backend reads use one existing atomic snapshot, like StateStore.read_snapshot;
they do not create ledger locks, update counters, poll, or mutate records.
"""

import json
import os
from pathlib import Path
import stat

from app.flow.artifacts import ArtifactError, identifier, relative_path
from app.flow.artifact_store import ArtifactStore
from app.flow.artifact_registration import (
    RegistrationError, RegistrationEvidenceError, RegistrationResult, register_fake_result,
)
from app.flow.fake_adapter import FakeFlowAdapter
from app.flow.models import Job, JobState


def _require(condition, code='FAKE_REGISTRATION_EVIDENCE_MISMATCH'):
    if not condition: raise RegistrationEvidenceError(code)


def _job_snapshot(job):
    _require(isinstance(job, Job), 'FAKE_REGISTRATION_REQUIRES_JOB')
    try:
        snapshot = Job.from_dict(job.to_dict())
        _require(snapshot.state in (JobState.DOWNLOADED, JobState.REVIEWED),
                 'FAKE_REGISTRATION_REQUIRES_DOWNLOADED_JOB')
        for value in (snapshot.task.job_id, snapshot.asset_id, snapshot.operation_key):
            identifier(value)
        _require(snapshot.task.contains_personal_media is False, 'PERSONAL_MEDIA_DISABLED')
        return snapshot
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
        raise RegistrationEvidenceError('FAKE_REGISTRATION_INVALID_JOB') from None


def _paths(adapter, job, artifact_store, root_id, project_root):
    if not isinstance(artifact_store, ArtifactStore):
        raise RegistrationError('FAKE_REGISTRATION_REQUIRES_ARTIFACT_STORE')
    try:
        project = Path(project_root)
        # Reuse local-drive and reparse checks for the explicit project/backend
        # paths, without creating directories, changing roots, or publishing.
        backend_paths = ArtifactStore(project_root=project, roots={'backend': adapter.directory})
        backend = backend_paths.resolve('backend', 'fake_backend.json')
        _require(Path(adapter.backend.path) == backend, 'FAKE_BACKEND_LOCATION_MISMATCH')
        relative_path(job.result_file_path)
        result = project.joinpath(*job.result_file_path.split('/'))
        identifier(root_id)
        if root_id not in artifact_store.roots:
            raise RegistrationError('UNAPPROVED_FAKE_REGISTRATION_ROOT')
        within_root = result.relative_to(artifact_store.roots[root_id]).as_posix()
        if artifact_store.resolve(root_id, within_root) != result:
            raise RegistrationError('FAKE_REGISTRATION_PATH_MISMATCH')
        return backend, result
    except (ArtifactError, OSError, TypeError, ValueError, AttributeError):
        raise RegistrationError('FAKE_REGISTRATION_PATH_INVALID') from None


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result, 'FAKE_BACKEND_DUPLICATE_JSON_FIELD')
        result[key] = value
    return result


def _backend_snapshot(path):
    try:
        # Refuse links and special files; do not let a missing backend turn into
        # JSONLedger's empty default. No backend methods are called here.
        info = path.stat()
        _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'FAKE_BACKEND_NOT_REGULAR_FILE')
        with path.open('rb') as stream:
            opened = os.fstat(stream.fileno())
            _require(stat.S_ISREG(opened.st_mode) and opened.st_nlink == 1
                     and (opened.st_dev, opened.st_ino) == (info.st_dev, info.st_ino),
                     'FAKE_BACKEND_REPLACED')
            raw = stream.read()
        data = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(RegistrationEvidenceError('FAKE_BACKEND_NONFINITE_JSON')))
    except FileNotFoundError:
        raise RegistrationEvidenceError('FAKE_BACKEND_MISSING') from None
    except (ValueError, UnicodeError, RecursionError):
        raise RegistrationEvidenceError('FAKE_BACKEND_CORRUPT') from None
    except OSError:
        raise RegistrationError('FAKE_BACKEND_UNAVAILABLE') from None
    _require(isinstance(data, dict), 'FAKE_BACKEND_CORRUPT')
    _require(type(data.get('schema_version')) is int and data['schema_version'] == 1
             and data.get('simulation') is True and isinstance(data.get('operations'), dict),
             'FAKE_BACKEND_CORRUPT')
    return data['operations']


def register_completed_fake_job(*, adapter, job, artifact_store, root_id, project_root) -> RegistrationResult:
    """Verify a DOWNLOADED/REVIEWED Fake Job, then register its existing JSON.

    RegistrationBusy and RegistrationConflict propagate unchanged. Retry only
    this function with the same evidence/file; no download, generation, polling,
    Job mutation, backend write, or automatic retry occurs here.
    """
    # Preserve check_backend's exact-type and non-personal constraints, rather
    # than introducing a wrapper/subclass that its policy would reject.
    _require(type(adapter) is FakeFlowAdapter, 'EXACT_FAKE_ADAPTER_REQUIRED')
    snapshot = _job_snapshot(job)
    backend, result = _paths(adapter, snapshot, artifact_store, root_id, project_root)
    operations = _backend_snapshot(backend)
    _require(snapshot.operation_key in operations, 'FAKE_OPERATION_NOT_FOUND')
    matches = []
    for key, row in operations.items():
        _require(isinstance(row, dict) and isinstance(row.get('asset_id'), str) and bool(row['asset_id']),
                 'FAKE_BACKEND_CORRUPT')
        if row['asset_id'] == snapshot.asset_id: matches.append(key)
    _require(matches == [snapshot.operation_key], 'FAKE_ASSET_OPERATION_MISMATCH')
    row = operations[snapshot.operation_key]
    _require(row.get('outcome') == 'completed', 'FAKE_OPERATION_NOT_COMPLETED')
    _require(row.get('input_key') == snapshot.task.input_key, 'FAKE_INPUT_MISMATCH')
    _require(type(row.get('outputs')) is int and row['outputs'] == snapshot.task.settings.outputs,
             'FAKE_OUTPUT_COUNT_MISMATCH')
    expected = {'kind': 'fake_flow_metadata_only', 'not_media': True,
                'asset_id': row['asset_id'], 'operation_key': snapshot.operation_key,
                'outputs': row['outputs']}
    expected_json = (json.dumps(expected, indent=2) + '\n').encode('utf-8')
    # The legacy serializer's key order, indentation, and trailing newline are
    # intentional. Never parse/rewrite the result file to manufacture evidence.
    return register_fake_result(store=artifact_store, root_id=root_id, result_path=result,
        job_id=snapshot.task.job_id, asset_id=snapshot.asset_id,
        operation_key=snapshot.operation_key, expected_json=expected_json)
