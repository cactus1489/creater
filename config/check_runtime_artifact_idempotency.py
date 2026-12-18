"""Test-only existing-job diagnostic. No capture, browser or production changes.

Normal retries use the ORIGINAL run directory. Failure injection uses a new,
minimal copy of its ledger/receipt, with the SAME job, PNG and ArtifactStore.
An already registered original receipt is never downgraded or rewritten.
"""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch

from app.flow.artifact_store import ArtifactStore
from app.flow.artifacts import Artifact, MAX_DOCUMENT_BYTES
from app.flow.online_browser_port import OnlineBrowserPort
from app.flow.online_run_store import OnlineRunStore
from app.flow.online_execution_barrier import OnlineExecutionBarrier, writer_guard
from app.flow.playwright_runtime import LocalPlaywrightRuntime, _path
from app.flow import runtime_artifact_registration as registration


class CheckError(RuntimeError):
    pass


def _require(condition, code):
    if not condition:
        raise CheckError('IDEMPOTENCY_'+code)


def _read(path, limit):
    path = _path(path)
    with path.open('rb') as stream:
        raw = stream.read(limit+1)
    _require(len(raw) <= limit, 'FILE_TOO_LARGE')
    _path(path)
    return raw


def _receipt_path(runs, job_id):
    return _path(runs.directory/'runtime_artifacts'/(hashlib.sha256(job_id.encode()).hexdigest()+'.json'))


def _snapshot(runs, store, root_id, job_id, *, pending_allowed=False):
    record = registration._record(runs, job_id)
    root = store.resolve(root_id, 'runtime_registration_probe.png').parent
    receipt_path = _receipt_path(runs, job_id)
    binding = dict(schema_version=1, record=record.to_dict(), root_id=root_id,
                   root_path=os.path.normcase(str(root)))
    receipt = registration._read_receipt(receipt_path, binding)
    allowed = ('registered', 'registration_pending') if pending_allowed else ('registered',)
    _require(receipt['state'] in allowed, 'RECEIPT_NOT_REGISTERED')
    artifact = Artifact.from_dict(receipt['artifact'])
    _require(store.load(root_id, artifact.relative_path) == artifact, 'ARTIFACT_MISMATCH')
    source = store.resolve(root_id, artifact.relative_path)
    manifest = store.manifest_path(root_id, artifact.relative_path)
    manifest_names, matching = [], 0
    for path in sorted(manifest.parent.glob('*.json')):
        item = Artifact.from_json(_read(path, MAX_DOCUMENT_BYTES))
        manifest_names.append(path.name)
        matching += item.artifact_id == artifact.artifact_id
    _require(matching == 1, 'DUPLICATE_ARTIFACT_ID')
    png = _read(source, 4*1024*1024)
    _require(hashlib.sha256(png).hexdigest() == artifact.sha256 and len(png) == artifact.size_bytes,
             'PNG_MISMATCH')
    protected = dict(png_bytes=png, png_mtime=source.stat().st_mtime_ns,
        manifest_bytes=_read(manifest, MAX_DOCUMENT_BYTES), manifest_mtime=manifest.stat().st_mtime_ns,
        receipt_bytes=_read(receipt_path, MAX_DOCUMENT_BYTES), receipt_mtime=receipt_path.stat().st_mtime_ns,
        run_record_bytes=_read(runs.path, MAX_DOCUMENT_BYTES), run_record_mtime=runs.path.stat().st_mtime_ns,
        manifest_files=tuple(manifest_names))
    summary = dict(artifact_id=artifact.artifact_id, artifact_count=len(manifest_names),
        matching_artifact_count=matching, sha256=artifact.sha256, size_bytes=artifact.size_bytes,
        receipt_state=receipt['state'], record_state=record.state, record_revision=record.revision)
    return summary, protected, receipt


def _result(result):
    return dict(ok=result.ok, code=result.code, status=result.status,
        artifact_id=result.artifact.artifact_id if result.artifact else '',
        artifact_registered=result.artifact_registered, run_linked=result.run_linked,
        retryable=result.retryable)


def _copy_recovery(runs, store, root_id, job_id, summary, protected, receipt):
    # Only two metadata files are copied. The PNG/manifest stay in their ORIGINAL
    # approved physical root, so identity and content must remain identical.
    with writer_guard(runs.directory,'run') as domain:
        parent = _path(domain.directory)
    work = _path(Path(tempfile.mkdtemp(prefix='runtime_idempotency_', dir=parent)))
    copy_root = work/'runs'
    copy_root.mkdir()
    domain_paths={role:work/('runs' if role=='run' else role) for role in
                  ('approval','ledger','run','coordinator','execution')}
    for folder in domain_paths.values(): folder.mkdir(exist_ok=True)
    OnlineExecutionBarrier.initialize(work,stores=domain_paths,purpose='local_diagnostic')
    with (copy_root/'online_runs.json').open('xb') as stream:
        raw = protected['run_record_bytes']
        _require(stream.write(raw) == len(raw), 'COPY_SHORT_WRITE')
        stream.flush()
        os.fsync(stream.fileno())
    copy_runs = OnlineRunStore(copy_root)
    (copy_root/'runtime_artifacts').mkdir()
    copy_path = _receipt_path(copy_runs, job_id)
    pending = {**receipt, 'state':'registration_pending'}
    registration._write_receipt(copy_path, pending)  # Test fixture only.
    original_writer = registration._write_receipt
    def fail_copy_commit(path, value):
        if path == copy_path and value['state'] == 'registered':
            raise OSError('injected copy-only receipt commit failure')
        return original_writer(path, value)
    args = dict(run_store=copy_runs, artifact_store=store, root_id=root_id, job_id=job_id)
    with patch.object(registration, '_write_receipt', side_effect=fail_copy_commit):
        failed = registration.capture_and_register_runtime_fixture(**args)
    failure_summary, _, _ = _snapshot(copy_runs, store, root_id, job_id, pending_allowed=True)
    _require(not failed.ok and failed.code == 'RUNTIME_ARTIFACT_LINK_PENDING'
        and failed.artifact_registered and not failed.run_linked and failed.retryable
        and failure_summary['receipt_state'] == 'registration_pending'
        and failed.artifact.artifact_id == summary['artifact_id'], 'EXPECTED_LINK_FAILURE_NOT_OBSERVED')
    resumed = registration.capture_and_register_runtime_fixture(**args)
    _require(resumed.ok and resumed.run_linked and resumed.artifact_registered
             and resumed.artifact.artifact_id == summary['artifact_id'], 'RECOVERY_FAILED')
    after, copy_protected, _ = _snapshot(copy_runs, store, root_id, job_id)
    _require(copy_protected['run_record_bytes'] == protected['run_record_bytes'], 'COPY_RECORD_CHANGED')
    _require(after == summary, 'RECOVERY_ID_OR_CONTENT_CHANGED')
    return dict(isolated_copy=True, run_directory=str(copy_root), job_id=job_id,
        failure={**_result(failed), 'receipt_state':failure_summary['receipt_state']},
        recovery_result=_result(resumed), after=after)


def verify_existing(*, run_directory, job_id, artifact_root, root_id,
                    check_recovery=False, expected_artifact_id=None):
    """File-only test API; CLI is Sandbox-only. Never constructs a Port/Runtime."""
    runs = OnlineRunStore(Path(run_directory))
    store = ArtifactStore(project_root=runs.directory, roots={},
                          sandbox_roots={root_id:Path(artifact_root)})
    before, protected, receipt = _snapshot(runs, store, root_id, job_id)
    if expected_artifact_id is not None:
        _require(before['artifact_id'] == expected_artifact_id, 'EXPECTED_ARTIFACT_ID_MISMATCH')
    retries, recovery = [], None
    with ExitStack() as stack:
        # Diagnostic assertions only; no production hook or transport is added.
        for cls, method in ((OnlineBrowserPort, 'start'), (OnlineBrowserPort, 'check_local_fixture'),
                            (LocalPlaywrightRuntime, 'start')):
            stack.enter_context(patch.object(cls, method, side_effect=CheckError('IDEMPOTENCY_BROWSER_CALL_FORBIDDEN')))
        for _ in range(2):
            result = registration.capture_and_register_runtime_fixture(run_store=runs,
                job_id=job_id, artifact_store=store, root_id=root_id)
            _require(result.ok and result.artifact_registered and result.run_linked
                and result.artifact.artifact_id == before['artifact_id']
                and result.capture_result is None, 'RETRY_FAILED')
            retries.append(_result(result))
        if check_recovery:
            recovery = _copy_recovery(runs, store, root_id, job_id, before, protected, receipt)
    after, current, _ = _snapshot(runs, store, root_id, job_id)
    unchanged = {key: value == current[key] for key, value in protected.items()}
    _require(before == after and all(unchanged.values()), 'ORIGINAL_CHANGED')
    return dict(ok=True, code='RUNTIME_ARTIFACT_IDEMPOTENCY_OK', job_id=job_id,
        run_directory=str(runs.directory), before=before, after=after,
        unchanged=unchanged, retries=retries, recovery=recovery,
        browser_started=False, capture_executed=False, external_service_actions=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Sandbox existing-job registration idempotency diagnostic')
    parser.add_argument('--verify-existing-job', action='store_true')
    parser.add_argument('--check-recovery', action='store_true')
    parser.add_argument('--run-directory', required=True)
    parser.add_argument('--job-id', required=True)
    parser.add_argument('--artifact-root', required=True)
    parser.add_argument('--root-id', required=True)
    parser.add_argument('--expected-artifact-id')
    args = parser.parse_args(argv)
    if not args.verify_existing_job:
        print(json.dumps(dict(ok=False, code='IDEMPOTENCY_OPT_IN_REQUIRED')))
        return 1
    if os.name != 'nt' or os.environ.get('USERNAME') != 'WDAGUtilityAccount':
        print(json.dumps(dict(ok=False, code='IDEMPOTENCY_SANDBOX_REQUIRED')))
        return 1
    try:
        allowed = _path(Path(os.environ['LOCALAPPDATA'])/'SunnyAIReels')
        _require(all(_path(Path(p)).is_relative_to(allowed)
            for p in (args.run_directory, args.artifact_root)), 'LOCAL_SANDBOX_PATH_REQUIRED')
        result = verify_existing(run_directory=args.run_directory, job_id=args.job_id,
            artifact_root=args.artifact_root, root_id=args.root_id, check_recovery=args.check_recovery,
            expected_artifact_id=args.expected_artifact_id)
    except CheckError as error:
        print(json.dumps(dict(ok=False, code=str(error))))
        return 1
    except Exception:
        print(json.dumps(dict(ok=False, code='IDEMPOTENCY_VALIDATION_FAILED')))
        return 1
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
