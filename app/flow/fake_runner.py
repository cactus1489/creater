"""Opt-in synthetic Fake execution followed by immutable artifact registration.

One fresh job gets at most one existing Engine tick. Completed jobs only register;
other persisted states never trigger automatic polling, downloads, or retries.
The CLI creates a new owned workspace; repeated CLI calls only register its result.
"""

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path

from app.editor.local_reel import PROJECT_ROOT
from app.planner.reel_plan import JOBS_ROOT
from app.identity.store import identifier
from app.flow.artifact_store import ArtifactStore
from app.flow.artifact_registration import RegistrationResult, RegistrationError, RegistrationBusy, RegistrationConflict
from app.flow.fake_artifact_registration import register_completed_fake_job
from app.flow.fake_adapter import FakeFlowAdapter
from app.flow.engine import FlowEngine, KST
from app.flow.models import Job, JobState, TaskSpec, GenerationSettings
from app.flow.policy import PriceRule, DailyLimits, RunApproval, PolicyBlocked, check_backend
from app.flow.state_store import StateStore, StoreBusy, file_lock


ROOT_ID = 'fake_results'
DEMO_JOB_ID = 'fake_runner_image'
CONTEXT = {'schema_version': 1, 'mode': 'fake_artifact_runner', 'job_id': DEMO_JOB_ID}


@dataclass(frozen=True)
class FakeRunResult:
    job: Job
    registration: RegistrationResult | None
    status: str

    @property
    def registered(self):
        return self.registration is not None and self.registration.registered is True


def run_fake_job_once(*, state_store, adapter, job_id, approval, artifact_store, root_id,
                      project_root, rules, limits, clock=None, start=True) -> FakeRunResult:
    """Run a previously unattempted job once, then register if complete.

    Caller supplies existing project stores and approval; no implied approvals
    or root defaults. Registration errors propagate separately from engine work.
    Set start=False for registration-only execution. Incomplete jobs return
    not_ready without automatic continuation on subsequent invocations.
    """
    identifier(job_id)
    if not isinstance(state_store, StateStore) or not isinstance(artifact_store, ArtifactStore):
        raise ValueError('FAKE_RUNNER_REQUIRES_STORES')
    if not isinstance(approval, RunApproval) or not isinstance(limits, DailyLimits):
        raise ValueError('FAKE_RUNNER_REQUIRES_APPROVAL_AND_LIMITS')
    if type(start) is not bool or Path(project_root) != PROJECT_ROOT:
        raise ValueError('FAKE_RUNNER_PROJECT_OR_START_INVALID')
    boundary = ArtifactStore(project_root=project_root, roots={'project': PROJECT_ROOT})
    state_path = boundary.resolve('project', (state_store.directory / 'flow_state.json').relative_to(PROJECT_ROOT).as_posix())
    if state_store.path != state_path or state_store.ledger.path != state_path:
        raise ValueError('FAKE_RUNNER_STATE_PATH_MISMATCH')
    jobs = state_store.read_snapshot()
    if job_id not in jobs: raise ValueError('FAKE_RUNNER_JOB_NOT_FOUND')
    job = jobs[job_id]
    # Engine returns early for completed jobs, so retain exact-type policy here
    # for registration-only calls too. No adapter wrapper is introduced.
    check_backend(adapter, job.task)
    backend_path = boundary.resolve('project', (adapter.directory / 'fake_backend.json').relative_to(PROJECT_ROOT).as_posix())
    if adapter.backend.path != backend_path: raise ValueError('FAKE_RUNNER_BACKEND_PATH_MISMATCH')
    identifier(root_id)
    if root_id not in artifact_store.roots: raise ValueError('UNAPPROVED_FAKE_ARTIFACT_ROOT')
    destination = state_store.directory / 'downloads' / f'{job_id}.fake_artifact.json'
    artifact_store.resolve(root_id, destination.relative_to(artifact_store.roots[root_id]).as_posix())
    # A separate runner lock protects the eligibility decision as well as the
    # tick. Engine's job lock alone cannot stop two stale PENDING snapshots from
    # turning into successive ticks. Never nest Engine's own job lock here.
    runner_lock = boundary.resolve('project', (state_store.directory / 'runner_locks' /
        f'{job_id}.lock').relative_to(PROJECT_ROOT).as_posix())
    with file_lock(runner_lock):
        job = state_store.read_snapshot()[job_id]
        check_backend(adapter, job.task)
        if (start and job.state in (JobState.PENDING, JobState.READY) and job.attempts == 0
                and job.operation_key is None and job.asset_id is None):
            engine = FlowEngine(state_store, adapter, rules=rules, limits=limits, clock=clock)
            job = engine.tick(job_id, approval)
        if job.state not in (JobState.DOWNLOADED, JobState.REVIEWED):
            return FakeRunResult(job, None, 'not_ready')
        registration = register_completed_fake_job(adapter=adapter, job=job,
            artifact_store=artifact_store, root_id=root_id, project_root=project_root)
        return FakeRunResult(job, registration, 'registered')


def _demo_task(work_date):
    return TaskSpec(DEMO_JOB_ID, work_date, 1, 'a' * 64, ('b' * 64,), GenerationSettings('fake-image-v1', 'image'))


def _run_directory(value):
    candidate = Path(value)
    if not candidate.is_absolute(): candidate = PROJECT_ROOT / candidate
    if '..' in candidate.parts: raise ValueError('UNSAFE_FAKE_RUN_DIRECTORY')
    boundary = ArtifactStore(project_root=PROJECT_ROOT, roots={'jobs': JOBS_ROOT})
    return boundary.resolve('jobs', candidate.relative_to(JOBS_ROOT).as_posix())


def _context(directory, *, create):
    boundary = ArtifactStore(project_root=PROJECT_ROOT, roots={'run': directory})
    path = boundary.resolve('run', 'fake-runner-context.json')
    if create:
        with path.open('xb') as stream:
            stream.write((json.dumps(CONTEXT, sort_keys=True) + '\n').encode('utf-8'))
            stream.flush()
            os.fsync(stream.fileno())
    else:
        with path.open('rb') as stream:
            raw = stream.read(4097)
        if len(raw) > 4096: raise ValueError('FAKE_RUNNER_CONTEXT_INVALID')
        data = json.loads(raw)
        if (not isinstance(data, dict) or data != CONTEXT
                or type(data.get('schema_version')) is not int):
            raise ValueError('FAKE_RUNNER_CONTEXT_INVALID')
    return boundary


def _report(*, state=None, registered=False, phase, status, result=None):
    report = {'mode': 'fake_only', 'job_id': DEMO_JOB_ID, 'state': state,
              'phase': phase, 'status': status, 'registered': registered,
              'real_generations': 0, 'network_used': False}
    if result is not None:
        report.update(job_id=result.job.task.job_id, state=result.job.state.value,
                      result_file_path=result.job.result_file_path, asset_id=result.job.asset_id,
                      operation_key=result.job.operation_key)
        if result.registration is not None:
            report.update(artifact_id=result.registration.artifact.artifact_id,
                root_id=result.registration.artifact.root_id,
                relative_path=result.registration.artifact.relative_path)
    print(json.dumps(report, ensure_ascii=False, indent=2))


def main(argv=None):
    parser = argparse.ArgumentParser(description='Synthetic Fake job and artifact registration only; no browser/network.')
    parser.add_argument('--demo', action='store_true', required=True)
    parser.add_argument('--directory', type=Path, required=True)
    args = parser.parse_args(argv)
    state_store = None
    phase = 'prepare'
    try:
        directory = _run_directory(args.directory)
        fresh = not directory.exists()
        if fresh: directory.mkdir(parents=True, exist_ok=False)
        # Unknown existing workspaces are rejected before creating any lock or
        # changing their files. Only this CLI's synthetic context may be reopened.
        boundary = _context(directory, create=fresh)
        lock = boundary.resolve('run', 'runner.lock')
        with file_lock(lock):
            downloads = boundary.resolve('run', 'state/downloads')
            backend_dir = boundary.resolve('run', 'backend')
            if fresh:
                downloads.mkdir(parents=True, exist_ok=False)
                backend_dir.mkdir(exist_ok=False)
            artifacts = ArtifactStore(project_root=PROJECT_ROOT, roots={ROOT_ID: downloads})
            adapter = FakeFlowAdapter(backend_dir)
            state_store = StateStore(boundary.resolve('run', 'state'))
            now = datetime.now(timezone.utc)
            if fresh:
                task = _demo_task(now.astimezone(KST).date().isoformat())
                state_store.register(task, now=now)
            else:
                jobs = state_store.read_snapshot()
                if set(jobs) != {DEMO_JOB_ID}: raise ValueError('FAKE_RUNNER_CONTEXT_CHANGED')
                task = jobs[DEMO_JOB_ID].task
                if task != _demo_task(task.work_date): raise ValueError('FAKE_RUNNER_CONTEXT_CHANGED')
            # Explicit --demo permits fixed synthetic hashes only, following the
            # existing Engine demo's virtual-credit approval. No live approval.
            approval = RunApproval(task.input_key, True, True, True, 'google_flow',
                                   ('reference_upload', 'image_generation'), 'synthetic_only')
            phase = 'execute'
            result = run_fake_job_once(state_store=state_store, adapter=adapter,
                job_id=task.job_id, approval=approval, artifact_store=artifacts,
                root_id=ROOT_ID, project_root=PROJECT_ROOT,
                rules=[PriceRule('fake-image-v1', 'image', '2', source='synthetic_fixture')],
                limits=DailyLimits(1, '2'), start=fresh)
        # Emit success only after the workspace lock has been released cleanly.
        _report(registered=result.registered, phase='registration' if result.registered else 'execute',
                status=result.status, result=result)
        return 0 if result.registered else 2
    except RegistrationError as error:
        state = None
        if state_store is not None:
            try: state = state_store.read_snapshot()[DEMO_JOB_ID].state.value
            except (OSError, ValueError, KeyError): pass
        if isinstance(error, RegistrationBusy): code, status = 3, 'registration_busy'
        elif isinstance(error, RegistrationConflict): code, status = 4, 'registration_conflict'
        else: code, status = 5, 'registration_failed'
        _report(state=state, phase='registration', status=status)
        return code
    except StoreBusy:
        _report(phase=phase, status='runner_busy')
        return 3
    except (OSError, ValueError):
        _report(phase=phase, status='runner_failed')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
