"""Pure independent capability checks. No browser, transport or cost reservation.

Call every required capability before starting a composite action, then recheck
immediately before each side effect using the latest approval-store revision.
Approval snapshots are not authenticated user-consent credentials.
"""
from datetime import datetime
from app.flow.online_approval import OnlineApproval, UploadEvidence, instant


class OnlinePolicyDenied(ValueError):
    pass


def _require(condition, code):
    if not condition:
        raise OnlinePolicyDenied(code)


class OnlinePolicy:
    def require(self, approval, action, *, service, project_id, task_key, session_id,
                revision, now, origin=None, prompt_sha256=None, uploads=None, root_id=None):
        _require(type(approval) is OnlineApproval, 'ONLINE_APPROVAL_REQUIRED')
        _require(type(action) is str and action in OnlineApproval.PERMISSIONS, 'ONLINE_ACTION_UNKNOWN')
        _require(type(now) is datetime and now.tzinfo is not None and now.utcoffset() is not None,
                 'ONLINE_CLOCK_INVALID')
        _require(not approval.revoked, 'ONLINE_APPROVAL_REVOKED')
        _require(instant(approval.valid_from) <= now < instant(approval.expires_at), 'ONLINE_APPROVAL_EXPIRED')
        _require(type(revision) is int and revision == approval.revision, 'ONLINE_REVISION_MISMATCH')
        for name, actual in (('service',service), ('project_id',project_id), ('task_key',task_key), ('session_id',session_id)):
            _require(type(actual) is str and actual == getattr(approval,name), 'ONLINE_SCOPE_MISMATCH')
        _require(getattr(approval,action) is True, 'ONLINE_PERMISSION_DENIED')
        if action == 'network':
            _require(type(origin) is str and origin in approval.origins, 'ONLINE_ORIGIN_DENIED')
        elif action == 'prompt':
            _require(bool(approval.prompt_sha256) and prompt_sha256 == approval.prompt_sha256,
                     'ONLINE_PROMPT_MISMATCH')
        elif action == 'upload':
            _require(type(uploads) is tuple and bool(uploads)
                     and all(type(x) is UploadEvidence for x in uploads)
                     and len(uploads) == len(set(uploads))
                     and all(x in approval.uploads for x in uploads), 'ONLINE_UPLOAD_MISMATCH')
        elif action == 'download':
            _require(type(root_id) is str and root_id in approval.root_ids, 'ONLINE_STORAGE_DENIED')
        elif action == 'generation':
            # A permission bit alone can never authorize real paid submission.
            raise OnlinePolicyDenied('ONLINE_COST_CONTROL_REQUIRED')
