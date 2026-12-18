"""Real Playwright, strictly local fixture only and network-disabled Sandbox only.

Construction is prepare-only. start requires explicit approval. No real driver
is imported during normal module import; unit tests inject a driver. Sync API
resources belong to the starting thread. Raw pages/contexts never leave here.
"""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import stat
import struct
import subprocess
import tempfile
from threading import get_ident
from uuid import uuid4

from app.flow.online_approval import identifier
from app.flow.state_store import file_lock


FIXTURE_TITLE = 'Local runtime fixture'
FIXTURE_TEXT = 'local-runtime-dom-ok'
FIXTURE_HTML = ("<!doctype html><meta http-equiv='Content-Security-Policy' "
                "content=\"default-src 'none'; connect-src 'none'; base-uri 'none'; form-action 'none'\">"
                f"<title>{FIXTURE_TITLE}</title><p id='result'>{FIXTURE_TEXT}</p>")


class LocalRuntimeError(RuntimeError):
    pass


def _path(value, *, readonly_binary=False):
    path = Path(value)
    if not path.is_absolute() or '..' in path.parts or str(path).startswith(('\\\\', '//')):
        raise LocalRuntimeError('LOCAL_RUNTIME_PATH_INVALID')
    if os.name == 'nt':
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) == 4:
            raise LocalRuntimeError('LOCAL_RUNTIME_PATH_INVALID')
    for part in (*reversed(path.parents), path):
        try: info = part.lstat()
        except FileNotFoundError: break
        if (stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or (not readonly_binary and stat.S_ISREG(info.st_mode) and info.st_nlink != 1)):
            raise LocalRuntimeError('LOCAL_RUNTIME_PATH_INVALID')
    return path


@dataclass(frozen=True)
class LocalRuntimeConfig:
    session_root: Path
    executable_path: Path
    profile_name: str

    def __post_init__(self):
        try:
            identifier(self.profile_name)
            root, executable = _path(self.session_root), _path(self.executable_path,readonly_binary=True)
            if (type(self.session_root) is not type(root) or not self.profile_name.startswith('runtime_')
                    or executable.name.lower() != 'chrome.exe' or not executable.is_file()
                    or root == Path(root.anchor) or root == executable.parent
                    or root.is_relative_to(executable.parent) or executable.is_relative_to(root)):
                raise ValueError()
        except (OSError, ValueError, TypeError):
            raise LocalRuntimeError('LOCAL_RUNTIME_CONFIGURATION_INVALID') from None

    @property
    def profile_path(self): return _path(self.session_root / 'profiles' / self.profile_name)
    @property
    def lock_path(self): return _path(self.session_root / 'locks' / (self.profile_name + '.lock'))
    @property
    def temporary_path(self): return _path(self.session_root / 'temp')


@dataclass(frozen=True)
class LocalFixtureEvidence:
    title: str
    text: str
    screenshot_path: str
    sha256: str
    size_bytes: int
    width: int
    height: int


def _sandbox_guard(config):
    # Username prevents accidental host use; the VM/network-disabled .wsb is the
    # isolation boundary, not this check. Query interfaces only, send no packets.
    if os.name != 'nt' or os.environ.get('USERNAME') != 'WDAGUtilityAccount':
        raise LocalRuntimeError('LOCAL_RUNTIME_SANDBOX_REQUIRED')
    try:
        allowed = _path(Path(os.environ['LOCALAPPDATA']) / 'SunnyAIReels')
        root = _path(config.session_root)
        if not root.is_relative_to(allowed): raise ValueError()
        if any(os.environ.get(name) != str(config.temporary_path) for name in ('TEMP','TMP','TMPDIR')):
            raise ValueError()
        # Windows component binaries legitimately link into WinSxS. This is a
        # read-only executable path, not a writable profile/PNG destination.
        shell = _path(Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe',readonly_binary=True)
        command = ("$ErrorActionPreference='Stop'; try { "
                   "if (@(Get-NetAdapter -IncludeHidden | Where-Object { $_.Status -eq 'Up' }).Count) { exit 10 }; "
                   "if (@(Get-Process -Name chrome,chromium,msedge,firefox,headless_shell,chrome-headless-shell "
                   "-ErrorAction SilentlyContinue).Count) { exit 11 }; exit 0 } catch { exit 20 }")
        result = subprocess.run([str(shell),'-NoProfile','-NonInteractive','-Command',command],
            capture_output=True, timeout=15, creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    except Exception:
        raise LocalRuntimeError('LOCAL_RUNTIME_SANDBOX_GUARD_FAILED') from None
    if result.returncode == 10: raise LocalRuntimeError('LOCAL_RUNTIME_NETWORK_NOT_DISABLED')
    if result.returncode == 11: raise LocalRuntimeError('LOCAL_RUNTIME_BROWSER_ALREADY_RUNNING')
    if result.returncode != 0: raise LocalRuntimeError('LOCAL_RUNTIME_SANDBOX_GUARD_FAILED')


def _driver():
    from playwright.sync_api import sync_playwright
    return sync_playwright().start()  # Installed runtime only; never installs/downloads.


class LocalPlaywrightRuntime:
    def __init__(self, config, *, _driver_factory=None):
        if type(config) is not LocalRuntimeConfig: raise LocalRuntimeError('LOCAL_RUNTIME_CONFIGURATION_INVALID')
        self.config = config
        self._driver_factory = _driver_factory or _driver
        self._driver, self._context, self._page, self._lock = None, None, None, None
        self._owner = None
        self._started_once, self._claimed = False, False
        self._context_closed = False
        self.closed, self.browser_launched = False, False

    def _thread(self):
        if self._owner is not None and self._owner != get_ident():
            raise LocalRuntimeError('LOCAL_RUNTIME_OWNER_THREAD_REQUIRED')

    def start(self, *, approved=False):
        if approved is not True: raise LocalRuntimeError('LOCAL_RUNTIME_APPROVAL_REQUIRED')
        if self._started_once or self.closed: raise LocalRuntimeError('LOCAL_RUNTIME_ALREADY_STARTED')
        _sandbox_guard(self.config)  # Before profiles, driver or browser processes.
        self._owner, self._started_once = get_ident(), True
        try:
            for folder in (self.config.session_root, self.config.lock_path.parent,
                           self.config.profile_path.parent, self.config.temporary_path):
                _path(folder); folder.mkdir(parents=True, exist_ok=True); _path(folder)
            if self.config.profile_path.exists(): raise LocalRuntimeError('LOCAL_RUNTIME_PROFILE_REUSE_DISABLED')
            # Prepare empty coordination file; native lock still initializes byte 0.
            with self.config.lock_path.open('a+b',buffering=0): pass
            lock = file_lock(self.config.lock_path,root=self.config.session_root)
            lock.__enter__(); self._lock = lock
            self.config.profile_path.mkdir(exist_ok=False)
            self._driver = self._driver_factory()
            self._context = self._driver.chromium.launch_persistent_context(str(self.config.profile_path),
                executable_path=str(self.config.executable_path), headless=True, offline=True,
                service_workers='block', accept_downloads=False, permissions=[], timeout=15000,
                viewport={'width':360,'height':640}, device_scale_factor=1,
                args=['--disable-background-networking','--disable-component-update','--disable-sync',
                      '--no-first-run','--disable-default-apps'])
            self.browser_launched = True
            self._context.route('**/*',lambda route:route.abort())
            self._context.route_web_socket('**/*',lambda socket:socket.close())
            self._context.on('close',lambda *args:setattr(self,'_context_closed',True))
            self._page = self._context.new_page()
            self._page.goto('about:blank',timeout=5000)
        except Exception as error:
            code = str(error) if type(error) is LocalRuntimeError else 'LOCAL_RUNTIME_START_FAILED'
            try: self.close()
            except LocalRuntimeError: pass  # Retain resources/lock for caller's retry.
            raise LocalRuntimeError(code) from None

    def page_active(self):
        self._thread()
        return not self.closed and not self._context_closed and self._page is not None and not self._page.is_closed()

    def request(self, action, evidence):
        raise LocalRuntimeError('LOCAL_RUNTIME_REMOTE_ACTION_DISABLED')

    def check_local_fixture(self):
        self._thread()
        try:
            if not self.page_active(): raise ValueError()
            self._page.goto('about:blank',timeout=5000)
            self._page.set_content(FIXTURE_HTML,timeout=5000)
            title, text = self._page.title(), self._page.locator('#result').inner_text(timeout=5000)
            if self._page.url != 'about:blank' or title != FIXTURE_TITLE or text != FIXTURE_TEXT:
                raise ValueError()
            data = self._page.screenshot(type='png',timeout=5000)
            if (type(data) is not bytes or not 45 <= len(data) <= 4*1024*1024
                    or data[:16] != b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR'
                    or struct.unpack('>II',data[16:24]) != (360,640)
                    or data[-12:] != b'\x00\x00\x00\x00IEND\xaeB`\x82'):
                raise ValueError()
            output = _path(self.config.temporary_path / (self.config.profile_name+'_'+uuid4().hex+'.png'))
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=self.config.temporary_path,suffix='.tmp',delete=False) as stream:
                    temporary = Path(stream.name)
                    if stream.write(data) != len(data): raise OSError('short write')
                    stream.flush(); os.fsync(stream.fileno())
                _path(output)
                os.link(temporary,output)  # Atomic, never overwrite an existing name.
            finally:
                if temporary is not None and temporary.exists(): temporary.unlink()
            if output.read_bytes() != data: raise ValueError()
            return LocalFixtureEvidence(title,text,str(output),hashlib.sha256(data).hexdigest(),len(data),360,640)
        except Exception:
            try: self.close()
            except LocalRuntimeError: pass
            raise LocalRuntimeError('LOCAL_RUNTIME_FIXTURE_FAILED') from None

    def close(self):
        self._thread()
        try:
            if self._context is not None:
                if not self._context_closed: self._context.close()
                self._context, self._page = None, None
            if self._driver is not None:
                self._driver.stop(); self._driver = None
            if self._lock is not None:
                lock, self._lock = self._lock, None
                lock.__exit__(None,None,None)
            self.closed = True
        except Exception:
            raise LocalRuntimeError('LOCAL_RUNTIME_CLOSE_FAILED') from None
