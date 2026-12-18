"""Explicit offline BrowserPort/BrowserSession contract check, never a Flow run."""

import argparse
from datetime import date
import hashlib
import sys
from unittest.mock import patch
from uuid import uuid4

from app.flow.adapter import SubmissionUnknown
from app.flow.browser_port import BrowserBlocked
from app.flow.browser_session import BrowserSession, SessionConfig
from app.flow.models import TaskSpec
from app.flow.offline_browser_port import (OfflineBrowserPort, SyntheticPrompt, PROJECT_ID,
    FIXTURE_REFERENCE_HASH, FIXTURE_SETTINGS, FIXTURE_SHA256, CSP)
from app.flow.policy import check_backend, PolicyBlocked
from app.flow.sandbox_smoke import _browser_running, _close_session, _png_valid, SmokeError


def _require(condition, code):
    if not condition: raise BrowserBlocked(code)


def _task(payload, run_id, suffix):
    return TaskSpec("fixture_" + run_id + suffix, date.today().isoformat(), 1, payload.sha256,
                    (FIXTURE_REFERENCE_HASH,), FIXTURE_SETTINGS, project_id=PROJECT_ID)


def run_port_check(*, approved=False):
    if approved is not True:
        raise BrowserBlocked("BROWSER_LAUNCH_APPROVAL_REQUIRED")
    run_id = uuid4().hex
    try:
        config = SessionConfig.from_environment("port_" + run_id)
        _require(config.session_root is not None, "OFFLINE_SANDBOX_SESSION_REQUIRED")
    except ValueError:
        raise BrowserBlocked("OFFLINE_PORT_CONFIGURATION_INVALID") from None
    if _browser_running(): raise BrowserBlocked("BROWSER_ALREADY_RUNNING")
    session, port = BrowserSession(config), None
    try:
        session.start(approved=True)
        first = SyntheticPrompt("Synthetic offline prompt " + run_id, "no external resources")
        second = SyntheticPrompt("Synthetic ambiguous prompt " + run_id, "no external resources")
        port = OfflineBrowserPort(session, [first, second])
        port.initialize()
        _require(port.project_exists(PROJECT_ID) and port.session_active(), "OFFLINE_PORT_NOT_READY")
        _require(port.is_logged_in() is False and session.is_logged_in() is False, "OFFLINE_LOGIN_MUST_BE_FALSE")
        task, key = _task(first, run_id, "a"), "fixture_" + run_id
        submitted = port.submit(task, key)
        _require(submitted.status == "submitted", "OFFLINE_SUBMIT_CHECK_FAILED")
        _require(port.get_operation(submitted.remote_job_id) == submitted, "OFFLINE_READ_CHECK_FAILED")
        for duplicate_key in (key, key + "_duplicate"):
            try: port.submit(task, duplicate_key)
            except BrowserBlocked: pass
            else: raise BrowserBlocked("OFFLINE_DUPLICATE_CHECK_FAILED")
        _require(port.submission_count() == 1, "OFFLINE_DUPLICATE_CHECK_FAILED")
        _require(port.advance_operation(submitted.remote_job_id, "generating").status == "generating", "OFFLINE_STATE_CHECK_FAILED")
        completed = port.advance_operation(submitted.remote_job_id, "completed")
        asset = port.get_asset(completed.asset_id)
        output = config.temporary_path / ("port_fixture_" + run_id + ".png")
        port.download(asset, output)
        raw = output.read_bytes()
        _require(_png_valid(raw) and hashlib.sha256(raw).hexdigest() == FIXTURE_SHA256, "OFFLINE_RESULT_CHECK_FAILED")

        ambiguous_task, ambiguous_key = _task(second, run_id, "b"), "uncertain_" + run_id
        # Local, synthetic fault injection: the DOM click succeeds but Python
        # cannot read its receipt. No service or network operation is involved.
        with patch.object(port, "_read_dom", side_effect=RuntimeError("synthetic acknowledgement loss")):
            try: port.submit(ambiguous_task, ambiguous_key)
            except SubmissionUnknown: pass
            else: raise BrowserBlocked("OFFLINE_UNCERTAINTY_CHECK_FAILED")
        try: port.submit(ambiguous_task, ambiguous_key)
        except SubmissionUnknown: pass
        else: raise BrowserBlocked("OFFLINE_RESUBMIT_CHECK_FAILED")
        _require(port.submission_count() == 2, "OFFLINE_RESUBMIT_CHECK_FAILED")
        observed = port.find_operation(PROJECT_ID, ambiguous_key, ambiguous_task.input_key)
        _require(observed is not None and observed.status == "submitted", "OFFLINE_RECONCILIATION_CHECK_FAILED")
        _require(port.submission_count() == 2, "OFFLINE_RESUBMIT_CHECK_FAILED")

        settings = config.launch_settings()
        _require(settings["offline"] is True and settings["service_workers"] == "block"
                 and settings["accept_downloads"] is False and "connect-src 'none'" in CSP,
                 "OFFLINE_NETWORK_POLICY_CHANGED")
        try: check_backend(port, task)
        except PolicyBlocked as error:
            _require(str(error) == "LIVE_FLOW_DISABLED", "OFFLINE_ENGINE_POLICY_CHANGED")
        else: raise BrowserBlocked("OFFLINE_ENGINE_POLICY_CHANGED")
        result = {"mode": "offline_port_contract", "login_state": False, "engine_connected": False,
                  "artifact": str(output), "checks": ["PORT_CONTRACT_OK", "PROMPT_HASH_OK",
                  "FAKE_SUBMISSION_OK", "STATE_TRANSITIONS_OK", "RESULT_INTEGRITY_OK",
                  "DUPLICATE_BLOCKED", "UNCERTAIN_NO_RESUBMIT_OK", "NETWORK_POLICY_UNCHANGED",
                  "LOGIN_FALSE", "ENGINE_POLICY_BLOCKED"]}
    finally:
        _close_session(port if port is not None else session)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="Offline synthetic BrowserPort contract check only")
    parser.add_argument("--port-test", action="store_true")
    parser.add_argument("--approve-browser-launch", action="store_true")
    args = parser.parse_args(argv)
    if not args.port_test:
        print("PORT_TEST_REQUIRED", file=sys.stderr); return 1
    try: result = run_port_check(approved=args.approve_browser_launch)
    except (BrowserBlocked, SubmissionUnknown, SmokeError) as error:
        print(str(error), file=sys.stderr); return 1
    except KeyboardInterrupt:
        print("OFFLINE_PORT_CHECK_INTERRUPTED", file=sys.stderr); return 130
    except Exception:
        print("OFFLINE_PORT_CHECK_FAILED", file=sys.stderr); return 1
    for check in result["checks"]: print(check)
    print("FIXTURE_PNG", result["artifact"])
    print("CLEANUP_OK")
    return 0


if __name__ == "__main__": raise SystemExit(main())
