"""Prepare-only online runner with optional verified local records.

No browser/adapter/engine, payload reader, transport, download or subprocess.
Store reads may create/use the existing store's coordination lock. Supplying
run_store and job_id persists/reuses a prepared record; omitting both preserves
the original validation-only API. A prepare_only result is not an execution permit;
future side effects must revalidate the latest approval immediately beforehand.
"""
from dataclasses import asdict, dataclass, replace
import hashlib

from app.flow.online_approval import ApprovalError, OnlineApproval, canonical, digest, identifier
from app.flow.online_approval_store import OnlineApprovalStore
from app.flow.online_preflight import OnlinePreflight, PreflightRequest, PreflightResult


@dataclass(frozen=True)
class OnlinePlan:
    service: str
    project_id: str
    task_key: str
    session_id: str
    actions: tuple[str, ...]

    def __post_init__(self):
        try:
            for value in (self.service, self.project_id, self.session_id):
                identifier(value)
            digest(self.task_key)
            if (type(self.actions) is not tuple or not self.actions
                    or any(type(x) is not str or x not in OnlineApproval.PERMISSIONS for x in self.actions)
                    or len(set(self.actions)) != len(self.actions)):
                raise ValueError()
        except (ApprovalError, ValueError, TypeError):
            raise ValueError('ONLINE_RUNNER_INVALID_PLAN') from None


@dataclass(frozen=True)
class OnlineRunResult:
    status: str
    code: str
    plan_id: str = ''
    expected_revision: int | None = None
    approval_revision: int | None = None
    retryable: bool = False
    executed: bool = False
    record_id: str = ''  # Run Store's job_id is its record key, not a new UUID.
    record_state: str = ''
    record_revision: int | None = None


# Never expose arbitrary exception messages or future unreviewed policy codes.
_SAFE_DENIALS = frozenset((
    'ONLINE_APPROVAL_REQUIRED', 'ONLINE_ACTION_UNKNOWN', 'ONLINE_CLOCK_INVALID',
    'ONLINE_APPROVAL_REVOKED', 'ONLINE_APPROVAL_EXPIRED', 'ONLINE_REVISION_MISMATCH',
    'ONLINE_SCOPE_MISMATCH', 'ONLINE_PERMISSION_DENIED', 'ONLINE_ORIGIN_DENIED',
    'ONLINE_PROMPT_MISMATCH', 'ONLINE_UPLOAD_MISMATCH', 'ONLINE_STORAGE_DENIED',
    'ONLINE_COST_CONTROL_REQUIRED', 'ONLINE_PREFLIGHT_INVALID_REQUEST',
    'ONLINE_APPROVAL_STORE_BUSY', 'ONLINE_APPROVAL_NOT_FOUND',
    'ONLINE_APPROVAL_STORE_INVALID', 'ONLINE_PREFLIGHT_DENIED',
))


def _plan_id(plan, request):
    """Versioned canonical identity includes approval id/revision and all scopes.

    Set-like fields are sorted, so equivalent declaration ordering is immaterial.
    No time, random id, store location, approval snapshot, or payload is included.
    """
    planned, requested = asdict(plan), asdict(request)
    planned['actions'] = sorted(planned['actions'])
    requested['actions'] = sorted(requested['actions'])
    requested['origins'] = sorted(requested['origins'])
    requested['uploads'] = sorted(requested['uploads'], key=canonical)
    raw = canonical({'schema_version': 1, 'mode': 'prepare_only',
                     'plan': planned, 'request': requested}).encode('utf-8')
    return 'online_plan_' + hashlib.sha256(raw).hexdigest()


def run_online_prepare(*, store: OnlineApprovalStore, plan: OnlinePlan,
                       request: PreflightRequest, clock=None, run_store=None,
                       job_id=None) -> OnlineRunResult:
    """Compare plan and request, read latest approval once, return safe summary.

    Supply run_store and job_id together for persistence; neither means validation
    only. No auto revision adoption/retry, consent issuance, or online execution.
    Same canonical request yields the same id, including on denied attempts.
    """
    if (type(store) is not OnlineApprovalStore or type(plan) is not OnlinePlan
            or type(request) is not PreflightRequest or (clock is not None and not callable(clock))):
        return OnlineRunResult('denied', 'ONLINE_RUNNER_INVALID_INPUT')
    if (run_store is None) != (job_id is None):
        return OnlineRunResult('denied', 'ONLINE_RUNNER_INVALID_INPUT')
    if run_store is not None:
        # RunStore imports OnlinePlan: defer the reverse dependency until call
        # time, after both modules have completed initialization.
        from app.flow.online_run_store import OnlineRunStore, OnlineRunRecord, RunConflict, RunStoreError
        from app.flow.state_store import StoreBusy
        if type(run_store) is not OnlineRunStore:
            return OnlineRunResult('denied', 'ONLINE_RUNNER_INVALID_INPUT')
        try:
            identifier(job_id)
        except ApprovalError:
            return OnlineRunResult('denied', 'ONLINE_RUNNER_INVALID_INPUT')
    plan_id = ''
    expected_revision = request.expected_revision
    try:
        # Frozen local snapshots, never replace expected_revision from the store.
        request, plan = replace(request), replace(plan)
        if (any(getattr(plan, key) != getattr(request, key)
                for key in ('service', 'project_id', 'task_key', 'session_id'))
                or set(plan.actions) != set(request.actions)):
            return OnlineRunResult('denied', 'ONLINE_RUNNER_PLAN_MISMATCH',
                                   expected_revision=expected_revision)
        plan_id = _plan_id(plan, request)
        result = OnlinePreflight(store, clock=clock).check(request)
        if type(result) is not PreflightResult:
            return OnlineRunResult('denied', 'ONLINE_RUNNER_PREFLIGHT_DENIED',plan_id,expected_revision)
        revision = result.revision if type(result.revision) is int and result.revision > 0 else None
        if result.allowed is not True:
            code = result.code if type(result.code) is str and result.code in _SAFE_DENIALS else 'ONLINE_RUNNER_PREFLIGHT_DENIED'
            return OnlineRunResult('denied',code,plan_id,expected_revision,revision,
                                   retryable=code == 'ONLINE_APPROVAL_STORE_BUSY')
        if result.code != 'ONLINE_PREFLIGHT_OK' or revision != expected_revision:
            return OnlineRunResult('denied','ONLINE_RUNNER_PREFLIGHT_DENIED',plan_id,expected_revision,revision)
        if 'generation' in plan.actions:
            return OnlineRunResult('denied','ONLINE_COST_CONTROL_REQUIRED',plan_id,expected_revision,revision)
        if run_store is not None:
            expected = OnlineRunRecord(plan_id=plan_id, job_id=job_id,
                plan=replace(plan, actions=tuple(sorted(plan.actions))),
                approval_id=request.approval_id, expected_revision=expected_revision)
            try:
                saved = run_store.register(expected, reuse_prepared=True)
                if type(saved) is not OnlineRunRecord or saved != expected:
                    raise RunConflict('ONLINE_RUN_READBACK_MISMATCH')
            except StoreBusy:
                return OnlineRunResult('denied','ONLINE_RUN_STORE_BUSY',plan_id,expected_revision,revision,retryable=True)
            except RunConflict:
                return OnlineRunResult('denied','ONLINE_RUN_RECORD_CONFLICT',plan_id,expected_revision,revision)
            except RunStoreError:
                return OnlineRunResult('denied','ONLINE_RUN_STORE_INVALID',plan_id,expected_revision,revision)
            return OnlineRunResult('prepare_only','ONLINE_RUNNER_PREPARED',plan_id,expected_revision,revision,
                                   record_id=saved.job_id, record_state=saved.state, record_revision=saved.revision)
        return OnlineRunResult('prepare_only','ONLINE_RUNNER_PREPARED',plan_id,expected_revision,revision)
    except Exception:
        # Do not put exception text, paths, scopes or request contents in results.
        return OnlineRunResult('denied','ONLINE_RUNNER_INTERNAL_ERROR',plan_id,expected_revision)
