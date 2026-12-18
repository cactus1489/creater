"""Playwright session preparation only. No Flow URL, DOM or authentication code.

Import and prepare never launch a runtime. Explicit open-blank approval can
start an already installed runtime in a fresh, dedicated, offline profile.
Existing profiles cannot be reused in this phase. No credential inspection,
storage-state export, browser attachment, uploads or generation are provided.
"""

import argparse
from dataclasses import dataclass
from enum import Enum
import importlib.util
import json
import os
from pathlib import Path
import sys

from app.flow.state_store import file_lock, StoreBusy
from app.identity.store import identifier
from app.planner.reel_plan import JOBS_ROOT


PROFILES_ROOT = JOBS_ROOT / "browser_profiles"
PROJECT_ROOT = JOBS_ROOT.parent


def _local_path(value: str | Path) -> Path:
    """Validate without mkdir, resolving aliases or accepting UNC paths."""
    path = Path(value)
    if (not path.is_absolute() or ".." in path.parts
            or str(path).startswith(("\\\\", "//"))):
        raise ValueError("SESSION_LOCAL_ABSOLUTE_PATH_REQUIRED")
    if path.resolve() != path:
        raise ValueError("SESSION_PATH_REDIRECT_DISABLED")
    return path


class SessionError(RuntimeError):
    """Only fixed error codes leave the runtime boundary."""


class LoginState(str, Enum):
    UNKNOWN = "unknown"
    NEEDS_LOGIN = "needs_login"
    EXPIRED = "expired"
    AUTH_REQUIRED = "auth_required"
    AUTHENTICATED = "authenticated"
    CLOSED = "closed"
    ERROR = "session_error"


@dataclass(frozen=True)
class SessionConfig:
    profile_name: str = "sunny"
    timeout_ms: int = 15000
    session_root: Path | None = None
    executable_path: Path | None = None

    @classmethod
    def from_environment(cls, profile_name: str = "sunny"):
        root = os.environ.get("SUNNY_SESSION_ROOT", "")
        executable = os.environ.get("SUNNY_CHROMIUM_EXECUTABLE", "")
        if bool(root) != bool(executable):
            raise ValueError("SESSION_ENVIRONMENT_INCOMPLETE")
        return cls(profile_name, session_root=Path(root) if root else None,
                   executable_path=Path(executable) if executable else None)

    def __post_init__(self):
        identifier(self.profile_name)
        if self.profile_name in {"default", "system", "guest"}:
            raise ValueError("DEDICATED_PROFILE_NAME_REQUIRED")
        if type(self.timeout_ms) is not int or not 1000 <= self.timeout_ms <= 120000:
            raise ValueError("INVALID_SESSION_TIMEOUT")
        self.profile_path
        if self.session_root is not None:
            executable = _local_path(self.executable_path)
            if executable.name.lower() != "chrome.exe" or not executable.is_file():
                raise ValueError("CHROMIUM_EXECUTABLE_INVALID")

    def _sandbox_root(self) -> Path:
        if os.environ.get("USERNAME") != "WDAGUtilityAccount":
            raise ValueError("SANDBOX_SESSION_REQUIRED")
        if self.session_root is None or self.executable_path is None:
            raise ValueError("SESSION_ENVIRONMENT_INCOMPLETE")
        root = _local_path(self.session_root)
        allowed = _local_path(Path(os.environ.get("LOCALAPPDATA", "")) / "SunnyAIReels")
        if root != allowed and not root.is_relative_to(allowed):
            raise ValueError("SESSION_REQUIRES_LOCAL_APPDATA")
        # Read-only code, Python, package and browser trees cannot contain the
        # writable session, nor may the session contain one of those trees.
        readonly = [PROJECT_ROOT, Path(sys.base_prefix), Path(sys.prefix),
                    _local_path(self.executable_path).parent]
        readonly.extend(Path(value) for value in os.environ.get("PYTHONPATH", "").split(os.pathsep) if value)
        for source in readonly:
            source = source.resolve()
            if root == source or root.is_relative_to(source) or source.is_relative_to(root):
                raise ValueError("SESSION_STORAGE_OVERLAPS_READ_ONLY")
        temporary = _local_path(root / "temp")
        if any(os.environ.get(name) != str(temporary) for name in ("TEMP", "TMP", "TMPDIR")):
            raise ValueError("SESSION_TEMP_PATH_INVALID")
        return root

    @property
    def profile_path(self) -> Path:
        if self.session_root is not None:
            return _local_path(self._sandbox_root() / "profiles" / self.profile_name)
        if self.executable_path is not None:
            raise ValueError("SESSION_ENVIRONMENT_INCOMPLETE")
        # Reject lexical escapes before resolving, and reject junction/symlink
        # redirects. Never inspect Chrome's normal user-data directory.
        jobs = JOBS_ROOT.absolute()
        root = Path(PROFILES_ROOT).absolute()
        if root == jobs or not root.is_relative_to(jobs):
            raise ValueError("PROFILE_REQUIRES_JOBS_SUBDIRECTORY")
        path = root / self.profile_name
        if jobs.resolve() != jobs or root.resolve() != root or path.resolve() != path:
            raise ValueError("PROFILE_REDIRECT_DISABLED")
        return path

    @property
    def lock_path(self) -> Path:
        if self.session_root is not None:
            return _local_path(self._sandbox_root() / "locks" / (self.profile_name + ".lock"))
        return self.profile_path.parent / ".locks" / (self.profile_name + ".lock")

    @property
    def temporary_path(self) -> Path | None:
        return _local_path(self._sandbox_root() / "temp") if self.session_root is not None else None

    def launch_settings(self) -> dict:
        settings = {"headless": False, "offline": True, "service_workers": "block",
                    "accept_downloads": False, "timeout": self.timeout_ms}
        if self.executable_path is not None:
            executable = _local_path(self.executable_path)
            if executable.name.lower() != "chrome.exe" or not executable.is_file():
                raise ValueError("CHROMIUM_EXECUTABLE_INVALID")
            settings["executable_path"] = str(executable)
        return settings


def _start_runtime():
    """Lazy optional import. No installation, browser download or key lookup."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise SessionError("PLAYWRIGHT_NOT_INSTALLED") from None
    try:
        return sync_playwright().start()
    except Exception:
        raise SessionError("PLAYWRIGHT_RUNTIME_START_FAILED") from None


class BrowserSession:
    """Own one fresh profile and runtime. Not an enabled Flow BrowserPort.

    login_probe(page) is a read-only future UI boundary. Without an approved,
    observed DOM probe, UNKNOWN is the only honest active-session result.
    """

    def __init__(self, config: SessionConfig, *, runtime_factory=None, login_probe=None):
        if not isinstance(config, SessionConfig):
            raise ValueError("INVALID_SESSION_CONFIGURATION")
        self.config = config
        self.runtime_factory = runtime_factory or _start_runtime
        self.login_probe = login_probe or (lambda page: LoginState.UNKNOWN)
        self.last_error = None
        self._runtime = self._context = self._page = self._lock = None
        self._open = self._started = self._manual_requested = False

    def prepare(self) -> dict:
        path = self.config.profile_path
        sandbox = self.config.session_root is not None
        result = {"mode": "prepare_only", "profile_path": str(path) if sandbox else path.relative_to(JOBS_ROOT).as_posix(),
                "profile_root": "sandbox_local" if sandbox else "jobs", "playwright_installed": importlib.util.find_spec("playwright") is not None,
                "login_state": LoginState.UNKNOWN.value, "flow_navigation_enabled": False,
                "browser_started": False, "fresh_profile_required": True,
                "launch_settings": self.config.launch_settings()}
        if sandbox:
            result.update(lock_path=str(self.config.lock_path), temporary_path=str(self.config.temporary_path))
        return result

    def start(self, *, approved=False):
        if approved is not True:
            raise SessionError("BROWSER_LAUNCH_APPROVAL_REQUIRED")
        if self._runtime is not None or self._context is not None or self._lock is not None:
            raise SessionError("SESSION_ALREADY_STARTED")
        path = self.config.profile_path
        lock = file_lock(self.config.lock_path, root=self.config.session_root)
        try:
            lock.__enter__()
        except StoreBusy:
            raise SessionError("PROFILE_BUSY") from None
        except Exception:
            raise SessionError("PROFILE_LOCK_FAILED") from None
        self._lock = lock
        try:
            # Do not read any existing profile, its cookies, or its restored tabs.
            if path.exists():
                raise SessionError("PROFILE_REUSE_DISABLED")
            if self.config.temporary_path is not None:
                self.config.temporary_path.mkdir(parents=True, exist_ok=True)
            self._runtime = self.runtime_factory()
            path.mkdir(parents=True, exist_ok=False)
            self._context = self._runtime.chromium.launch_persistent_context(
                str(path), **self.config.launch_settings())
            self._context.route("**/*", lambda route: route.abort())
            self._context.on("close", self._window_closed)
            self._page = self._context.new_page()
            self._open = self._started = True
            self.navigate("about:blank")
            self.last_error = None
            return self
        except Exception as error:
            code = (str(error) if isinstance(error, SessionError)
                    and str(error) in {"PROFILE_REUSE_DISABLED", "PLAYWRIGHT_NOT_INSTALLED",
                                       "PLAYWRIGHT_RUNTIME_START_FAILED"} else "BROWSER_START_FAILED")
            try:
                self.close()
            except SessionError:
                pass
            self.last_error = code
            raise SessionError(code) from None

    def _window_closed(self, *args):
        self._open = False

    def session_active(self) -> bool:
        return self._open and self._context is not None

    def navigate(self, url: str):
        if url != "about:blank":
            raise SessionError("REMOTE_NAVIGATION_DISABLED")
        if not self.session_active():
            raise SessionError("SESSION_NOT_STARTED")
        try:
            self._page.goto("about:blank", timeout=self.config.timeout_ms)
        except Exception:
            self.last_error = "BLANK_NAVIGATION_FAILED"
            raise SessionError(self.last_error) from None

    def open_flow(self):
        raise SessionError("FLOW_NAVIGATION_DISABLED")

    def request_manual_login(self) -> LoginState:
        """Signal a future user action. No navigation, input, polling or login."""
        if not self.session_active():
            raise SessionError("SESSION_NOT_STARTED")
        self._manual_requested = True
        return LoginState.NEEDS_LOGIN

    def login_status(self) -> LoginState:
        if not self.session_active():
            if self.last_error == "BROWSER_CLOSE_FAILED" and (self._runtime is not None or self._context is not None):
                return LoginState.ERROR
            return LoginState.CLOSED if self._started else LoginState.UNKNOWN
        try:
            result = self.login_probe(self._page)
            if not isinstance(result, LoginState):
                raise ValueError()
            self.last_error = None
            if result == LoginState.UNKNOWN and self._manual_requested:
                return LoginState.NEEDS_LOGIN
            return result
        except Exception:
            self.last_error = "LOGIN_PROBE_FAILED"
            return LoginState.ERROR

    def is_logged_in(self) -> bool:
        return self.login_status() == LoginState.AUTHENTICATED

    def close(self):
        self._page = None
        self._open = False
        failed = False
        if self._context is not None:
            try:
                self._context.close()
                self._context = None
            except Exception:
                failed = True
        if self._runtime is not None:
            try:
                self._runtime.stop()
                self._runtime = self._context = None
            except Exception:
                failed = True
        # Retain failed resources and their lock for a later close attempt.
        if self._runtime is None and self._context is None and self._lock is not None:
            try:
                self._lock.__exit__(None, None, None)
                self._lock = None
            except Exception:
                failed = True
        if failed:
            self.last_error = "BROWSER_CLOSE_FAILED"
            raise SessionError(self.last_error) from None
        self.last_error = None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="브라우저 세션 준비 전용. Flow 접속·로그인·생성은 차단됩니다.")
    parser.add_argument("command", nargs="?", choices=("prepare", "open-blank"), default="prepare")
    parser.add_argument("--profile-name", default="sunny")
    parser.add_argument("--manual-login", action="store_true", help="수동 로그인 준비 상태만 요청; 실제 로그인 없음")
    parser.add_argument("--approve-browser-launch", action="store_true", help="빈 오프라인 브라우저 실행 명시 승인")
    args = parser.parse_args(argv)
    session = None
    result = 1
    try:
        session = BrowserSession(SessionConfig.from_environment(args.profile_name))
        if args.command == "prepare":
            print(json.dumps(session.prepare(), ensure_ascii=False, indent=2))
        else:
            session.start(approved=args.approve_browser_launch)
            if args.manual_login:
                session.request_manual_login()
            print("오프라인 빈 브라우저입니다. Flow 접속 및 실제 로그인은 차단되어 있습니다.")
            input("종료하려면 Enter를 누르세요. ")
        result = 0
    except (SessionError, ValueError) as error:
        code = str(error) if isinstance(error, SessionError) else "INVALID_SESSION_CONFIGURATION"
        print(code, file=sys.stderr)
    except (KeyboardInterrupt, EOFError):
        result = 1
    finally:
        if session is not None:
            try:
                session.close()
            except SessionError:
                print("BROWSER_CLOSE_FAILED", file=sys.stderr)
                result = 1
    return result


if __name__ == "__main__":
    raise SystemExit(main())
