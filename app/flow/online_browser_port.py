"""Online approval boundaries with surrogate or explicit offline fixture runtime.

Not an enabled Flow port. No remote transport, submission, upload or download.
Factories construct either the surrogate or LocalPlaywrightRuntime; the latter
does not launch until approval checks pass. No arbitrary runtime is supported.

An explicitly supplied common domain barrier covers approval checks, synchronous
runtime calls and success-result construction. Approval/Run stores must be bound
members of that domain. Session ownership is a separate lifetime lock; short job
locks are acquired AFTER the barrier. Recheck before/after calls for expiry and
trusted same-thread changes; never claim an issued operation was rolled back.
Only metadata reaches the surrogate, never user payload files.

Only prepared/revision=1 runs can use this local/surrogate port. Controller's
submitted_unknown/revision=2 and consumed attempts are NOT browser/submit grants.

Queries and prompt setters may repeat. Upload intent/success deduplication is
per Port lifetime, in memory, not crash-safe cross-session idempotency. Partial
overlap is refused; uncertain uploads are never automatically retried. Actual
uploads would require durable receipts before any live integration.
"""
from contextlib import contextmanager
from dataclasses import dataclass, replace
import hashlib
import re
from threading import RLock
from urllib.parse import urlsplit

from app.flow.online_approval import UploadEvidence, identifier
from app.flow.online_approval_store import OnlineApprovalStore
from app.flow.online_preflight import OnlinePreflight, PreflightRequest, PreflightResult
from app.flow.online_runner import OnlinePlan, run_online_prepare
from app.flow.online_run_store import OnlineRunRecord, OnlineRunStore, RunStoreError
from app.flow.state_store import StoreBusy
from app.flow.playwright_runtime import LocalPlaywrightRuntime, LocalFixtureEvidence
from app.flow.online_execution_barrier import (OnlineExecutionBarrier, BarrierError,
    BarrierBusy, writer_guard, validate_store)


@dataclass(frozen=True)
class OnlinePortResult:
    ok: bool
    code: str
    state: str
    retryable: bool = False
    login_state: str = 'unknown'
    simulated_only: bool = True
    executed: bool = False
    new_port_required: bool = False
    duplicate: bool = False
    local_evidence: LocalFixtureEvidence | None = None


class SimulatedBrowserRuntime:
    """Metadata-only test recorder, never a browser or authentication provider."""
    def __init__(self):
        self.requests = []
        self.closed = False
        self._claimed = False

    def request(self, action, evidence):
        if (self.closed or action not in ('navigate', 'request_manual_login', 'login_status',
                                          'fill_prompt', 'upload_references') or type(evidence) is not dict):
            raise ValueError('SIMULATED_RUNTIME_REQUEST_INVALID')
        self.requests.append((action, tuple(sorted(evidence.items()))))

    def close(self):
        self.closed = True


class _Denied(Exception):
    def __init__(self, code, retryable=False):
        self.code, self.retryable = code, retryable


_SAFE_CODES = frozenset((
    'ONLINE_APPROVAL_REQUIRED', 'ONLINE_ACTION_UNKNOWN', 'ONLINE_CLOCK_INVALID',
    'ONLINE_APPROVAL_REVOKED', 'ONLINE_APPROVAL_EXPIRED', 'ONLINE_REVISION_MISMATCH',
    'ONLINE_SCOPE_MISMATCH', 'ONLINE_PERMISSION_DENIED', 'ONLINE_ORIGIN_DENIED',
    'ONLINE_PROMPT_MISMATCH', 'ONLINE_UPLOAD_MISMATCH', 'ONLINE_STORAGE_DENIED',
    'ONLINE_COST_CONTROL_REQUIRED', 'ONLINE_PREFLIGHT_INVALID_REQUEST',
    'ONLINE_APPROVAL_STORE_BUSY', 'ONLINE_APPROVAL_NOT_FOUND', 'ONLINE_APPROVAL_STORE_INVALID',
    'ONLINE_PREFLIGHT_DENIED', 'ONLINE_RUNNER_PLAN_MISMATCH', 'ONLINE_RUNNER_INVALID_INPUT',
))


class OnlineBrowserPort:
    def __init__(self, *, approval_store, run_store, job_id, plan_id, plan, request,
                 barrier=None, runtime_factory=SimulatedBrowserRuntime, clock=None):
        if type(barrier) is not OnlineExecutionBarrier:
            raise ValueError('ONLINE_PORT_BARRIER_REQUIRED')
        try:
            if (type(approval_store) is not OnlineApprovalStore or type(run_store) is not OnlineRunStore
                    or type(plan) is not OnlinePlan or type(request) is not PreflightRequest
                    or not callable(runtime_factory) or (clock is not None and not callable(clock))
                    or type(plan_id) is not str or re.fullmatch(r'online_plan_[a-f0-9]{64}', plan_id) is None):
                raise ValueError()
            identifier(job_id)
            self._plan, self._request = replace(plan), replace(request)
            self._preflight = OnlinePreflight(approval_store, clock=clock)
        except (ValueError, TypeError):
            raise ValueError('ONLINE_PORT_INVALID_INPUT') from None
        self._approval_store, self._runs = approval_store, run_store
        self._barrier = barrier
        try:
            with self._authority(): pass
        except _Denied as error:
            raise ValueError(error.code) from None
        self._job_id, self._plan_id = job_id, plan_id
        self._factory, self._clock = runtime_factory, clock
        self._runtime, self._origin = None, None
        self._state, self._bound = 'new', False
        self._mutex = RLock()
        self._lease = None
        self._upload_intents, self._uploaded = set(), set()
        self._dispatching = False
        self._local_mode, self._real_executed = False, False

    @contextmanager
    def _authority(self):
        """Outer authority boundary, revalidated on every operation, never cached."""
        try:
            with self._barrier.hold():
                try:
                    for store, role in ((self._approval_store, 'approval'), (self._runs, 'run')):
                        validate_store(store, role, ValueError)
                        with writer_guard(store.directory, role) as domain:
                            if (domain.directory != self._barrier.directory
                                    or domain.domain_id != self._barrier.domain_id):
                                raise ValueError()
                except (BarrierError, ValueError, OSError, TypeError):
                    raise _Denied('ONLINE_PORT_DOMAIN_INVALID') from None
                yield
        except BarrierBusy:
            raise _Denied('ONLINE_PORT_BARRIER_BUSY', True) from None
        except BarrierError as error:
            code = ('ONLINE_PORT_LOCK_ORDER' if str(error) == 'ONLINE_BARRIER_LOCK_ORDER'
                    else 'ONLINE_PORT_DOMAIN_INVALID')
            raise _Denied(code) from None

    def _result(self, ok, code, *, retryable=False, login_state='unknown',
                new_port_required=False, duplicate=False, local_evidence=None):
        return OnlinePortResult(ok, code, self._state, retryable, login_state,
                                simulated_only=not self._local_mode, executed=self._real_executed,
                                new_port_required=new_port_required, duplicate=duplicate, local_evidence=local_evidence)

    def matches_run_record(self, record, *, run_store, require_active_local=False):
        """Identity/readiness snapshot; never an approval or execution permit."""
        with self._mutex:
            if type(require_active_local) is not bool:
                return False
            if require_active_local and (not self._local_mode or not self.session_active()):
                return False
            return (run_store is self._runs and type(record) is OnlineRunRecord
                and record.job_id == self._job_id and record.plan_id == self._plan_id
                and record.approval_id == self._request.approval_id
                and record.expected_revision == self._request.expected_revision
                and replace(record.plan, actions=tuple(sorted(record.plan.actions)))
                    == replace(self._plan, actions=tuple(sorted(self._plan.actions))))

    def _inactive(self):
        if self._state == 'closed':
            return self._result(False, 'ONLINE_PORT_CLOSED', new_port_required=True)
        if self._dispatching:
            return self._result(False, 'ONLINE_PORT_OPERATION_IN_PROGRESS', retryable=True)
        if self._state == 'blocked':
            return self._result(False, 'ONLINE_PORT_BLOCKED', new_port_required=True)
        if self._state == 'cleanup_failed':
            return self._result(False, 'ONLINE_PORT_CLEANUP_REQUIRED')
        if not self.session_active():
            return self._result(False, 'ONLINE_PORT_SESSION_NOT_ACTIVE')
        return None

    def _acquire_lease(self):
        lease = self._runs.session_lock(self._job_id)
        try:
            lease.__enter__()
        except StoreBusy:
            raise _Denied('ONLINE_PORT_SESSION_BUSY', True) from None
        except RunStoreError:
            raise _Denied('ONLINE_PORT_RUN_STORE_INVALID') from None
        self._lease = lease

    def _dispose(self):
        self._origin = None
        if self._runtime is not None:
            try:
                self._runtime.close()
            except Exception:
                return False  # Keep ownership for an explicit close retry.
            self._runtime = None
        if self._lease is not None:
            lease, self._lease = self._lease, None
            try:
                lease.__exit__(None, None, None)
            except Exception:
                # Shared file_lock closes its handle even if native unlock fails.
                return False
        return True

    def _deny(self, code, retryable=False):
        if self._state == 'closed':
            return self._result(False, 'ONLINE_PORT_CLOSED', new_port_required=True)
        if retryable and self._state == 'active':
            # No request was issued: retain the live surrogate and its ownership.
            return self._result(False, code, retryable=True)
        can_restart = retryable and self._runtime is None
        disposed = self._dispose()
        self._state = ('new' if can_restart else 'blocked') if disposed else 'cleanup_failed'
        return self._result(False, code, retryable=retryable and disposed,
                            new_port_required=disposed and self._state == 'blocked')

    @staticmethod
    def _safe_code(code):
        return code if type(code) is str and code in _SAFE_CODES else 'ONLINE_PORT_APPROVAL_DENIED'

    def _checked(self, request):
        result = self._preflight.check(request)
        if type(result) is not PreflightResult:
            raise _Denied('ONLINE_PORT_APPROVAL_DENIED')
        if result.allowed is not True:
            code = self._safe_code(result.code)
            raise _Denied(code, code == 'ONLINE_APPROVAL_STORE_BUSY')
        if (result.code != 'ONLINE_PREFLIGHT_OK' or type(result.revision) is not int
                or result.revision != self._request.expected_revision):
            raise _Denied('ONLINE_PORT_APPROVAL_DENIED')
        return result

    @contextmanager
    def _authorize(self, permission, *, origin=None, prompt_sha256='', items=()):
        try:
            with self._authority(), self._runs.job_lock(self._job_id):
                record = self._runs.get(self._job_id)
                if (type(record) is not OnlineRunRecord or record.job_id != self._job_id
                        or record.plan_id != self._plan_id or record.state != 'prepared' or record.revision != 1
                        or record.approval_id != self._request.approval_id
                        or record.expected_revision != self._request.expected_revision
                        or replace(record.plan, actions=tuple(sorted(record.plan.actions)))
                           != replace(self._plan, actions=tuple(sorted(self._plan.actions)))):
                    raise _Denied('ONLINE_PORT_RECORD_MISMATCH')
                if not self._bound:
                    # Public validation-only API reuses the existing plan-id
                    # algorithm without importing/duplicating its private helper.
                    prepared = run_online_prepare(store=self._approval_store, plan=self._plan,
                        request=self._request, clock=self._clock)
                    if prepared.status != 'prepare_only':
                        raise _Denied(self._safe_code(prepared.code), prepared.code == 'ONLINE_APPROVAL_STORE_BUSY')
                    if prepared.plan_id != self._plan_id:
                        raise _Denied('ONLINE_PORT_RECORD_MISMATCH')
                    self._bound = True  # Request binding only, never cached consent.
                full = self._checked(self._request)
                if permission not in full.checked_permissions:
                    raise _Denied('ONLINE_PORT_ACTION_OUTSIDE_PLAN')
                step = replace(self._request, actions=(permission,),
                    origins=() if permission == 'browser' else (origin,),
                    prompt_sha256=prompt_sha256, uploads=items, root_id='')
                self._checked(step)
                if origin is not None and origin not in self._request.origins:
                    raise _Denied('ONLINE_PORT_SCOPE_OUTSIDE_PLAN')
                if any(item not in self._request.uploads for item in items):
                    raise _Denied('ONLINE_PORT_SCOPE_OUTSIDE_PLAN')
                yield step  # Barrier/job ownership spans dispatch and result construction.
        except _Denied:
            raise
        except StoreBusy:
            raise _Denied('ONLINE_PORT_RUN_STORE_BUSY', True) from None
        except RunStoreError:
            raise _Denied('ONLINE_PORT_RUN_STORE_INVALID') from None
        except Exception:
            raise _Denied('ONLINE_PORT_VALIDATION_FAILED') from None

    def start(self):
        with self._mutex:
            if self._state != 'new':
                if self._state in ('active', 'starting'):
                    return self._result(False, 'ONLINE_PORT_ALREADY_STARTED')
                return self._inactive()
            issued = False
            try:
                self._acquire_lease()
                self._state = 'starting'
                with self._authorize('browser') as step:
                    self._checked(step)  # Last checkpoint before factory invocation.
                    try:
                        self._dispatching = True
                        issued = True
                        runtime = self._factory()
                    except Exception:
                        raise _Denied('ONLINE_PORT_RUNTIME_FAILED') from None
                    finally:
                        self._dispatching = False
                    if (type(runtime) not in (SimulatedBrowserRuntime,LocalPlaywrightRuntime) or runtime.closed or runtime._claimed):
                        raise _Denied('ONLINE_PORT_RUNTIME_INVALID')
                    runtime._claimed = True
                    self._runtime = runtime
                    if type(runtime) is LocalPlaywrightRuntime:
                        self._local_mode = True
                        self._checked(step)
                        try:
                            self._dispatching = True
                            runtime.start(approved=True)
                        except Exception:
                            raise _Denied('ONLINE_PORT_LOCAL_START_FAILED') from None
                        finally:
                            self._dispatching = False
                            self._real_executed = self._real_executed or runtime.browser_launched
                    self._checked(step)  # A changed grant cannot yield active success.
                    self._state = 'active'
                    return self._result(True, 'ONLINE_PORT_LOCAL_READY' if self._local_mode
                                        else 'ONLINE_PORT_SIMULATED_READY')
            except _Denied as error:
                return self._deny(error.code, error.retryable and not issued)
            except Exception:
                return self._deny('ONLINE_PORT_RUNTIME_FAILED')

    def session_active(self):
        """Memory-only surrogate liveness, never login or authorization proof."""
        with self._mutex:
            active = self._state == 'active' and self._runtime is not None and not self._runtime.closed
            if active and self._local_mode:
                try: return self._runtime.page_active()
                except Exception: return False
            return active

    def _perform(self, action, permission, *, origin=None, prompt_sha256='', items=()):
        with self._mutex:
            inactive = self._inactive()
            if inactive is not None:
                return inactive
            if self._local_mode:
                return self._result(False,'ONLINE_PORT_LOCAL_ONLY')
            if permission != 'network':
                origin = self._origin
                if origin is None:
                    return self._deny('ONLINE_PORT_NAVIGATION_REQUIRED')
            issued = False
            try:
                with self._authorize(permission, origin=origin, prompt_sha256=prompt_sha256, items=items) as step:
                    self._checked(step)
                    keys = {(origin, item) for item in items}
                    if permission == 'upload':
                        if any(key in self._upload_intents - self._uploaded for key in keys):
                            raise _Denied('ONLINE_PORT_UPLOAD_OUTCOME_UNKNOWN')
                        if keys <= self._uploaded:
                            return self._result(True, 'ONLINE_PORT_DUPLICATE_IGNORED', duplicate=True)
                        if keys & self._uploaded:
                            return self._result(False, 'ONLINE_PORT_UPLOAD_OVERLAP')
                        self._upload_intents.update(keys)  # Before the single attempt.
                    evidence = {'origin': origin}
                    if permission == 'prompt': evidence['sha256'] = prompt_sha256
                    if permission == 'upload': evidence['items'] = items
                    try:
                        issued = True
                        self._dispatching = True
                        self._runtime.request(action, evidence)
                    except Exception:
                        code = 'ONLINE_PORT_UPLOAD_OUTCOME_UNKNOWN' if permission == 'upload' else 'ONLINE_PORT_RUNTIME_FAILED'
                        raise _Denied(code) from None
                    finally:
                        self._dispatching = False
                    self._checked(step)
                    if permission == 'upload': self._uploaded.update(keys)
                    if permission == 'network': self._origin = origin
                    return self._result(True, 'ONLINE_PORT_SIMULATED_REQUEST',
                        login_state='needs_login' if action == 'request_manual_login' else 'unknown')
            except _Denied as error:
                # A post-dispatch denial is not safe to retry automatically.
                return self._deny(error.code, error.retryable and not issued)
            except Exception:
                return self._deny('ONLINE_PORT_RUNTIME_FAILED')

    def navigate(self, url):
        # Only HTTPS-origin metadata is accepted. No URL is ever opened. WSS,
        # WS, other transports and generic/background requests have no allow path.
        with self._mutex:
            inactive = self._inactive()
            if inactive is not None:
                return inactive
        try:
            if type(url) is not str or len(url) > 4096 or any(ord(c) <= 32 for c in url) or '\\' in url:
                raise ValueError()
            parsed = urlsplit(url)
            if (not url.startswith('https://') or parsed.scheme != 'https' or not parsed.hostname
                    or parsed.username is not None or parsed.password is not None):
                raise ValueError()
            parsed.port
            origin = 'https://' + parsed.netloc
        except (ValueError, TypeError):
            with self._mutex:
                return self._deny('ONLINE_PORT_TRANSPORT_BLOCKED')
        return self._perform('navigate', 'network', origin=origin)

    def request_manual_login(self):
        return self._perform('request_manual_login', 'login')

    def check_local_fixture(self):
        """Browser permission only: fixed about:blank HTML, DOM and local PNG."""
        with self._mutex:
            if self._state == 'active' and self._local_mode and not self.session_active():
                return self._deny('ONLINE_PORT_LOCAL_PAGE_CLOSED')
            inactive = self._inactive()
            if inactive is not None: return inactive
            if not self._local_mode: return self._result(False,'ONLINE_PORT_LOCAL_RUNTIME_REQUIRED')
            issued = False
            try:
                with self._authorize('browser') as step:
                    self._checked(step)
                    try:
                        self._dispatching = True
                        issued = True  # Capture may publish a PNG before the next grant check.
                        evidence = self._runtime.check_local_fixture()
                    except Exception:
                        raise _Denied('ONLINE_PORT_LOCAL_FIXTURE_FAILED') from None
                    finally:
                        self._dispatching = False
                    self._checked(step)
                    if type(evidence) is not LocalFixtureEvidence:
                        raise _Denied('ONLINE_PORT_LOCAL_FIXTURE_FAILED')
                    return self._result(True,'ONLINE_PORT_LOCAL_FIXTURE_OK',local_evidence=evidence)
            except _Denied as error:
                return self._deny(error.code,error.retryable and not issued)

    def login_status(self):
        # The surrogate never asserts that a real user is authenticated.
        return self._perform('login_status', 'login')

    def fill_prompt(self, payload):
        with self._mutex:
            inactive = self._inactive()
            if inactive is not None:
                return inactive
        try:
            if type(payload) is not str or not payload or len(payload) > 8000:
                raise ValueError()
            sha256 = hashlib.sha256(payload.encode('utf-8')).hexdigest()
        except (ValueError, TypeError, UnicodeError):
            with self._mutex:
                return self._deny('ONLINE_PORT_PROMPT_INVALID')
        return self._perform('fill_prompt', 'prompt', prompt_sha256=sha256)

    def upload_references(self, items):
        # Evidence only. Paths, streams, raw media bytes and file scanning are
        # deliberately unsupported at this stage.
        with self._mutex:
            inactive = self._inactive()
            if inactive is not None:
                return inactive
        if (type(items) is not tuple or not items or any(type(x) is not UploadEvidence for x in items)
                or len(items) != len(set(items))):
            with self._mutex:
                return self._deny('ONLINE_PORT_UPLOAD_INVALID')
        return self._perform('upload_references', 'upload', items=items)

    def close(self):
        """Local surrogate cleanup; never consult approvals or either store."""
        with self._mutex:
            if self._dispatching:
                # Only reentrant callbacks can reach here while the mutex is
                # owned; another thread waits until dispatch finishes.
                return self._result(False, 'ONLINE_PORT_OPERATION_IN_PROGRESS', retryable=True)
            if not self._dispose():
                self._state = 'cleanup_failed'
                return self._result(False, 'ONLINE_PORT_CLOSE_FAILED', retryable=True)
            self._state = 'closed'
            return self._result(True, 'ONLINE_PORT_CLOSED')
