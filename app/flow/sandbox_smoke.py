"""Explicitly approved Sandbox-only DOM/PNG/request-blocking integration check.

Importing this module never starts Playwright. Normal unittest discovery uses
fake runtimes; real execution requires both CLI switches and a local session.
"""

import argparse
import os
from pathlib import Path
import struct
import subprocess
import sys
from uuid import uuid4

from app.flow.browser_session import BrowserSession, SessionConfig, _local_path


TEST_HTML = ("<!doctype html><title>Sandbox DOM check</title>"
             "<p id='result'>sandbox-dom-ok</p>")
NETWORK_URL = "https://offline-check.invalid/ping"
_BROWSER_NAMES = "chrome,chromium,msedge,firefox,headless_shell,chrome-headless-shell,MiniBrowser"
_FETCH = """url => Promise.race([
    fetch(url).then(() => 'response', () => 'blocked'),
    new Promise(resolve => setTimeout(() => resolve('timeout'), 3000))
])"""


class SmokeError(RuntimeError):
    """Fixed diagnostic codes only; no browser exception or page data export."""


def _browser_running() -> bool:
    """Query local process names without reading command lines or profiles."""
    try:
        if os.name != "nt":
            raise ValueError()
        system = _local_path(os.environ.get("SystemRoot", ""))
        executable = _local_path(system / "System32/WindowsPowerShell/v1.0/powershell.exe")
        if not executable.is_file():
            raise ValueError()
        command = ("$ErrorActionPreference='Stop'; "
                   f"if (@(Get-Process -Name {_BROWSER_NAMES} -ErrorAction SilentlyContinue).Count) "
                   "{ exit 10 }; exit 0")
        result = subprocess.run([str(executable), "-NoProfile", "-NonInteractive", "-Command", command],
                                capture_output=True, timeout=15)
        if result.returncode not in (0, 10):
            raise ValueError()
        return result.returncode == 10
    except Exception:
        raise SmokeError("BROWSER_PROCESS_CHECK_FAILED") from None


def _png_valid(data: bytes) -> bool:
    # Validate the signature, IHDR dimensions and terminal IEND marker. The
    # screenshot itself comes from Chromium; no image library is installed.
    return (isinstance(data, bytes) and len(data) >= 45
            and data[:16] == b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
            and all(struct.unpack(">II", data[16:24]))
            and data[-12:] == b"\x00\x00\x00\x00IEND\xaeB`\x82")


def _close_session(session):
    # BrowserSession retains handles/locks when shutdown fails, allowing its
    # existing retry behavior to finish cleanup without forcibly unlocking.
    for _ in range(2):
        try:
            session.close()
            return
        except Exception:
            pass
    raise SmokeError("SMOKE_CLEANUP_FAILED")


def run_smoke(*, approved=False) -> dict:
    if approved is not True:
        raise SmokeError("BROWSER_LAUNCH_APPROVAL_REQUIRED")
    try:
        config = SessionConfig.from_environment("smoke_" + uuid4().hex)
        if config.session_root is None:
            raise SmokeError("SANDBOX_SESSION_REQUIRED")
    except ValueError:
        raise SmokeError("SMOKE_CONFIGURATION_INVALID") from None
    if _browser_running():
        raise SmokeError("BROWSER_ALREADY_RUNNING")
    session = BrowserSession(config)
    stage = "START"
    try:
        session.start(approved=True)
        stage = "PAGE"
        # Kept within this explicit test module; no public page/attachment API
        # is added to the production BrowserSession.
        page = session._page
        if page is None or page.url != "about:blank":
            raise SmokeError("SMOKE_PAGE_FAILED")

        stage = "DOM"
        page.set_content(TEST_HTML, timeout=5000)
        if (page.title() != "Sandbox DOM check"
                or page.locator("#result").inner_text() != "sandbox-dom-ok"):
            raise SmokeError("SMOKE_DOM_FAILED")

        stage = "PNG"
        data = page.screenshot(type="png", timeout=5000)
        if not _png_valid(data):
            raise SmokeError("SMOKE_PNG_FAILED")
        output = config.temporary_path / (config.profile_name + ".png")
        with output.open("xb") as stream:
            stream.write(data)
        if output.read_bytes() != data:
            raise SmokeError("SMOKE_PNG_FAILED")

        stage = "NETWORK"
        # Do not add/replace routes or enable networking: exercise the original
        # session's abort handler against a fixed reserved, non-service domain.
        with page.expect_event("requestfailed", predicate=lambda r: r.url == NETWORK_URL,
                               timeout=5000) as failed:
            outcome = page.evaluate(_FETCH, NETWORK_URL)
            if outcome != "blocked":
                raise SmokeError("SMOKE_NETWORK_FAILED")
        error = failed.value.failure
        if error != "net::ERR_FAILED":
            raise SmokeError("SMOKE_NETWORK_FAILED")
        result = {"checks": ["PAGE_OK", "DOM_OK", "SCREENSHOT", "NETWORK_BLOCKED"],
                  "profile_name": config.profile_name, "screenshot": str(output),
                  "network_error": error}
    except SmokeError:
        raise
    except Exception:
        raise SmokeError("SMOKE_" + stage + "_FAILED") from None
    finally:
        _close_session(session)
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Explicit offline Sandbox DOM/PNG/network smoke test")
    parser.add_argument("--smoke-test", action="store_true")
    parser.add_argument("--approve-browser-launch", action="store_true")
    args = parser.parse_args(argv)
    if not args.smoke_test:
        print("SMOKE_TEST_REQUIRED", file=sys.stderr)
        return 1
    try:
        result = run_smoke(approved=args.approve_browser_launch)
    except SmokeError as error:
        print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("SMOKE_INTERRUPTED", file=sys.stderr)
        return 130
    except Exception:
        print("SMOKE_FAILED", file=sys.stderr)
        return 1
    # Publish success markers only after cleanup has succeeded.
    print("PAGE_OK")
    print("DOM_OK")
    print("SCREENSHOT", result["screenshot"])
    print("NETWORK_BLOCKED", result["network_error"])
    print("CLEANUP_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
