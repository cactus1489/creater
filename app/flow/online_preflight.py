"""Read current online approvals and check a bounded, declarative request.

No executor, transport, file-payload reader, consent issuer, or budget ledger.
Hashes/evidence describe caller-supplied inputs; this module does not read user
files or prove that those hashes match future transmitted bytes.

A successful result describes ONE locked store-read snapshot, not a lease or
execution capability. Concurrent revocation after load is possible. Recheck
immediately before each future side effect; this preflight cannot authorize it.
"""
from dataclasses import dataclass
from datetime import datetime, timezone

from app.flow.online_approval import ApprovalError, OnlineApproval, UploadEvidence, digest, identifier
from app.flow.online_approval_store import OnlineApprovalStore, ApprovalConflict, ApprovalStoreError
from app.flow.online_policy import OnlinePolicy, OnlinePolicyDenied
from app.flow.state_store import StoreBusy


class PreflightInputError(ValueError):
    pass


@dataclass(frozen=True)
class PreflightRequest:
    approval_id: str
    expected_revision: int
    service: str
    project_id: str
    task_key: str
    session_id: str
    actions: tuple[str, ...]
    origins: tuple[str, ...] = ()
    prompt_sha256: str = ''
    uploads: tuple[UploadEvidence, ...] = ()
    root_id: str = ''

    def __post_init__(self):
        try:
            for value in (self.approval_id, self.service, self.project_id, self.session_id):
                identifier(value)
            digest(self.task_key)
            if type(self.expected_revision) is not int or self.expected_revision < 1:
                raise ValueError()
            if (type(self.actions) is not tuple or not self.actions
                    or any(type(x) is not str or x not in OnlineApproval.PERMISSIONS for x in self.actions)
                    or len(set(self.actions)) != len(self.actions)):
                raise ValueError()
            if (type(self.origins) is not tuple
                    or any(type(x) is not str or not x or len(x) > 2048 for x in self.origins)
                    or len(set(self.origins)) != len(self.origins)):
                raise ValueError()
            if (type(self.uploads) is not tuple or any(type(x) is not UploadEvidence for x in self.uploads)
                    or len(set(self.uploads)) != len(self.uploads)):
                raise ValueError()
            if type(self.prompt_sha256) is not str or type(self.root_id) is not str:
                raise ValueError()
            if self.prompt_sha256:
                digest(self.prompt_sha256)
            if self.root_id:
                identifier(self.root_id)
        except (ApprovalError, ValueError, TypeError):
            raise PreflightInputError('ONLINE_PREFLIGHT_INVALID_REQUEST') from None


@dataclass(frozen=True)
class PreflightResult:
    allowed: bool
    code: str
    revision: int | None = None
    checked_permissions: tuple[str, ...] = ()
    retryable: bool = False


# These are prerequisites, not permission inheritance: each bit is checked.
# Presence of payload scope additionally requires its corresponding permission.
_REQUIRED = {
    'browser': ('browser',),
    'network': ('browser', 'network'),
    'login': ('browser', 'network', 'login'),
    'prompt': ('browser', 'network', 'login', 'prompt'),
    'upload': ('browser', 'network', 'login', 'upload'),
    'generation': ('browser', 'network', 'login', 'prompt', 'generation'),
    'download': ('browser', 'network', 'login', 'download'),
}
_POLICY_CODES = frozenset((
    'ONLINE_APPROVAL_REQUIRED', 'ONLINE_ACTION_UNKNOWN', 'ONLINE_CLOCK_INVALID',
    'ONLINE_APPROVAL_REVOKED', 'ONLINE_APPROVAL_EXPIRED', 'ONLINE_REVISION_MISMATCH',
    'ONLINE_SCOPE_MISMATCH', 'ONLINE_PERMISSION_DENIED', 'ONLINE_ORIGIN_DENIED',
    'ONLINE_PROMPT_MISMATCH', 'ONLINE_UPLOAD_MISMATCH', 'ONLINE_STORAGE_DENIED',
    'ONLINE_COST_CONTROL_REQUIRED',
))


class OnlinePreflight:
    def __init__(self, store: OnlineApprovalStore, *, clock=None):
        if type(store) is not OnlineApprovalStore:
            raise PreflightInputError('ONLINE_PREFLIGHT_INVALID_STORE')
        if clock is not None and not callable(clock):
            raise PreflightInputError('ONLINE_CLOCK_INVALID')
        self.store = store
        self.clock = clock if clock is not None else lambda: datetime.now(timezone.utc)

    def check(self, request: PreflightRequest) -> PreflightResult:
        if type(request) is not PreflightRequest:
            return PreflightResult(False, 'ONLINE_PREFLIGHT_INVALID_REQUEST')
        # Do not accept caller-provided snapshots or cache successful approvals.
        try:
            approval = self.store.load(request.approval_id)
        except StoreBusy:
            return PreflightResult(False, 'ONLINE_APPROVAL_STORE_BUSY', retryable=True)
        except ApprovalConflict:
            return PreflightResult(False, 'ONLINE_REVISION_MISMATCH')
        except ApprovalStoreError as error:
            code = ('ONLINE_APPROVAL_NOT_FOUND' if str(error) == 'ONLINE_APPROVAL_NOT_FOUND'
                    else 'ONLINE_APPROVAL_STORE_INVALID')
            return PreflightResult(False, code)
        try:
            now = self.clock()  # After the read; never a timestamp from the request.
        except Exception:
            return PreflightResult(False, 'ONLINE_CLOCK_INVALID', approval.revision)

        actions = set(request.actions)
        if request.origins:
            actions.add('network')
        if request.prompt_sha256:
            actions.add('prompt')
        if request.uploads:
            actions.add('upload')
        if request.root_id:
            actions.add('download')
        required = {permission for action in actions for permission in _REQUIRED[action]}
        checked = []
        policy = OnlinePolicy()
        context = dict(service=request.service, project_id=request.project_id, task_key=request.task_key,
                       session_id=request.session_id, revision=request.expected_revision, now=now,
                       prompt_sha256=request.prompt_sha256, uploads=request.uploads, root_id=request.root_id)
        try:
            for permission in OnlineApproval.PERMISSIONS:
                if permission not in required:
                    continue
                if permission == 'network':
                    # Never treat an absent origin list as unrestricted access.
                    for origin in request.origins or (None,):
                        policy.require(approval, permission, origin=origin, **context)
                else:
                    policy.require(approval, permission, **context)
                checked.append(permission)
        except OnlinePolicyDenied as error:
            code = str(error) if str(error) in _POLICY_CODES else 'ONLINE_PREFLIGHT_DENIED'
            return PreflightResult(False, code, approval.revision, tuple(checked))
        # Existing policy also denies generation. Keep an independent final gate
        # so future policy changes cannot enable submission through preflight.
        if 'generation' in actions:
            return PreflightResult(False, 'ONLINE_COST_CONTROL_REQUIRED', approval.revision, tuple(checked))
        return PreflightResult(True, 'ONLINE_PREFLIGHT_OK', approval.revision, tuple(checked))
