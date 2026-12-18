"""Offline smoke contracts; real Chromium and the Playwright driver never run."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from io import StringIO
import base64
import importlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app.flow.browser_session import BrowserSession
from app.flow.state_store import file_lock

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jC7sAAAAASUVORK5CYII=')
PROJECT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT / 'config' / 'run-sandbox-session.ps1'
POWERSHELL = shutil.which('powershell') or shutil.which('pwsh')


class SmokeTests(unittest.TestCase):
    def setUp(self):
        self.smoke = importlib.import_module('app.flow.sandbox_smoke')
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.base = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.local = self.base / 'local'
        self.local.mkdir()
        self.root = self.local / 'SunnyAIReels'
        self.chrome = self.base / 'browser' / 'chrome.exe'
        self.chrome.parent.mkdir()
        self.chrome.write_bytes(b'synthetic non-executable fixture')
        self.stack.enter_context(patch.dict(os.environ, {
            'USERNAME': 'WDAGUtilityAccount', 'LOCALAPPDATA': str(self.local),
            'SUNNY_SESSION_ROOT': str(self.root), 'SUNNY_CHROMIUM_EXECUTABLE': str(self.chrome),
            'TEMP': str(self.root / 'temp'), 'TMP': str(self.root / 'temp'),
            'TMPDIR': str(self.root / 'temp'), 'PYTHONPATH': '',
        }))
        for name in ('socket.socket', 'socket.create_connection', 'socket.getaddrinfo', 'urllib.request.urlopen'):
            self.stack.enter_context(patch(name, side_effect=AssertionError('NO_NETWORK')))
        self.stack.enter_context(patch('app.flow.browser_session._start_runtime', side_effect=AssertionError('NO_REAL_DRIVER')))
        self.real_probe = self.smoke._browser_running
        self.probe = self.stack.enter_context(patch.object(self.smoke, '_browser_running', return_value=False))
        self.sessions = []
        self.addCleanup(self.cleanup_sessions)
        owner = self

        class Page:
            url = 'about:blank'
            dom = 'sandbox-dom-ok'
            png = PNG
            outcome = 'blocked'
            failure = 'net::ERR_FAILED'
            event_error = None

            def goto(page, url, **kwargs):
                if url != 'about:blank':
                    raise AssertionError('REMOTE_NAVIGATION')

            def set_content(page, html, **kwargs):
                if html != owner.smoke.TEST_HTML:
                    raise AssertionError('UNEXPECTED_HTML')

            def title(page):
                return 'Sandbox DOM check'

            def locator(page, selector):
                if selector != '#result':
                    raise AssertionError('UNEXPECTED_SELECTOR')
                return SimpleNamespace(inner_text=lambda: page.dom)

            def screenshot(page, **kwargs):
                return page.png

            def expect_event(page, event, *, predicate, timeout):
                if page.event_error:
                    raise page.event_error
                request = SimpleNamespace(url=owner.smoke.NETWORK_URL, failure=page.failure)
                if event != 'requestfailed' or not predicate(request):
                    raise AssertionError('UNEXPECTED_NETWORK_EVENT')
                class Event:
                    value = request
                    def __enter__(event):
                        return event
                    def __exit__(event, *args):
                        return False
                return Event()

            def evaluate(page, expression, url):
                if url != owner.smoke.NETWORK_URL:
                    raise AssertionError('UNEXPECTED_URL')
                return page.outcome

        self.page = Page()
        self.context = Mock()
        self.context.new_page.return_value = self.page
        self.runtime = SimpleNamespace(chromium=Mock(), stop=Mock())
        self.runtime.chromium.launch_persistent_context.return_value = self.context
        def session_factory(config):
            session = BrowserSession(config, runtime_factory=lambda: self.runtime)
            self.sessions.append(session)
            return session
        self.factory = self.stack.enter_context(patch.object(self.smoke, 'BrowserSession', side_effect=session_factory))

    def cleanup_sessions(self):
        if hasattr(self, 'runtime'):
            self.runtime.stop.side_effect = None
            self.context.close.side_effect = None
        for session in self.sessions:
            session.close()

    def assert_released(self, session):
        self.assertFalse(session.session_active())
        self.assertIsNone(session._lock)
        with file_lock(session.config.lock_path, root=self.root):
            pass

    def test_approval_is_a_strict_boolean_and_denial_creates_nothing(self):
        for approval in (False, None, 1, 'yes'):
            with self.subTest(approval=approval), self.assertRaisesRegex(self.smoke.SmokeError, 'BROWSER_LAUNCH_APPROVAL_REQUIRED'):
                self.smoke.run_smoke(approved=approval)
        self.factory.assert_not_called()
        self.probe.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_existing_browser_prevents_session_creation(self):
        self.probe.return_value = True
        with self.assertRaisesRegex(self.smoke.SmokeError, 'BROWSER_ALREADY_RUNNING'):
            self.smoke.run_smoke(approved=True)
        self.factory.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_unconfigured_host_paths_are_not_used(self):
        with patch.dict(os.environ, {'SUNNY_SESSION_ROOT': '', 'SUNNY_CHROMIUM_EXECUTABLE': ''}):
            with self.assertRaisesRegex(self.smoke.SmokeError, 'SANDBOX_SESSION_REQUIRED'):
                self.smoke.run_smoke(approved=True)
        self.factory.assert_not_called()

    def test_success_validates_dom_png_network_and_releases_lock(self):
        result = self.smoke.run_smoke(approved=True)
        self.assertEqual(result['checks'], ['PAGE_OK', 'DOM_OK', 'SCREENSHOT', 'NETWORK_BLOCKED'])
        self.assertEqual(result['network_error'], 'net::ERR_FAILED')
        output = Path(result['screenshot'])
        self.assertTrue(output.is_relative_to(self.root / 'temp'))
        self.assertEqual(output.read_bytes(), PNG)
        self.assertEqual(result['profile_name'], self.sessions[0].config.profile_name)
        self.assert_released(self.sessions[0])
        self.runtime.stop.assert_called_once()
        self.context.route.assert_called_once()
        pattern, handler = self.context.route.call_args.args
        self.assertEqual(pattern, '**/*')
        route = Mock()
        handler(route)
        route.abort.assert_called_once()
        self.context.cookies.assert_not_called()
        self.context.storage_state.assert_not_called()

    def test_every_run_uses_a_different_profile_and_screenshot(self):
        first = self.smoke.run_smoke(approved=True)
        second = self.smoke.run_smoke(approved=True)
        self.assertNotEqual(first['profile_name'], second['profile_name'])
        self.assertNotEqual(first['screenshot'], second['screenshot'])
        self.assertTrue(all(session.config.profile_path.is_dir() for session in self.sessions))

    def test_existing_profile_is_refused_instead_of_reused(self):
        name = 'smoke_' + '0' * 32
        (self.root / 'profiles' / name).mkdir(parents=True)
        with patch.object(self.smoke, 'uuid4', return_value=SimpleNamespace(hex='0' * 32)):
            with self.assertRaises(self.smoke.SmokeError):
                self.smoke.run_smoke(approved=True)
        self.runtime.chromium.launch_persistent_context.assert_not_called()
        self.assert_released(self.sessions[0])

    def test_each_validation_failure_closes_browser_and_unlocks(self):
        cases = [('url', 'unexpected'), ('dom', 'wrong'), ('png', b'not PNG'),
                 ('outcome', 'response'), ('outcome', 'timeout'),
                 ('failure', 'net::ERR_NAME_NOT_RESOLVED'),
                 ('event_error', TimeoutError('synthetic private details'))]
        for attribute, value in cases:
            with self.subTest(attribute=attribute, value=type(value).__name__):
                original = getattr(self.page, attribute)
                setattr(self.page, attribute, value)
                try:
                    with self.assertRaises(self.smoke.SmokeError) as caught:
                        self.smoke.run_smoke(approved=True)
                    self.assertNotIn('private', str(caught.exception))
                    self.assert_released(self.sessions[-1])
                finally:
                    setattr(self.page, attribute, original)

    def test_invalid_png_does_not_create_a_screenshot_file(self):
        self.page.png = b'\x89PNG\r\n\x1a\n'
        with self.assertRaisesRegex(self.smoke.SmokeError, 'SMOKE_PNG_FAILED'):
            self.smoke.run_smoke(approved=True)
        self.assertEqual(list((self.root / 'temp').glob('*.png')), [])

    def test_start_failure_is_redacted_and_unlocks(self):
        self.runtime.chromium.launch_persistent_context.side_effect = RuntimeError('synthetic private details')
        with self.assertRaisesRegex(self.smoke.SmokeError, '^SMOKE_START_FAILED$'):
            self.smoke.run_smoke(approved=True)
        self.assert_released(self.sessions[0])

    def test_transient_cleanup_error_is_retried(self):
        self.runtime.stop.side_effect = [RuntimeError('private'), None]
        self.smoke.run_smoke(approved=True)
        self.assertEqual(self.runtime.stop.call_count, 2)
        self.assert_released(self.sessions[0])

    def test_persistent_cleanup_error_is_never_reported_as_success(self):
        self.context.close.side_effect = RuntimeError('private')
        self.runtime.stop.side_effect = RuntimeError('private')
        with self.assertRaisesRegex(self.smoke.SmokeError, '^SMOKE_CLEANUP_FAILED$'):
            self.smoke.run_smoke(approved=True)
        self.assertEqual(self.runtime.stop.call_count, 2)

    def test_cli_requires_both_flags_and_never_launches_by_default(self):
        for args in ([], ['--smoke-test'], ['--approve-browser-launch']):
            with self.subTest(args=args), redirect_stderr(StringIO()):
                self.assertEqual(self.smoke.main(args), 1)
        self.factory.assert_not_called()

    def test_cli_success_prints_check_results_after_cleanup(self):
        output = StringIO()
        with redirect_stdout(output):
            self.assertEqual(self.smoke.main(['--smoke-test', '--approve-browser-launch']), 0)
        for marker in ('PAGE_OK', 'DOM_OK', 'SCREENSHOT', 'NETWORK_BLOCKED net::ERR_FAILED', 'CLEANUP_OK'):
            self.assertIn(marker, output.getvalue())
        self.assert_released(self.sessions[0])

    def test_cli_failure_returns_nonzero_and_no_success_markers(self):
        self.page.dom = 'wrong'
        output, error = StringIO(), StringIO()
        with redirect_stdout(output), redirect_stderr(error):
            self.assertEqual(self.smoke.main(['--smoke-test', '--approve-browser-launch']), 1)
        self.assertEqual(output.getvalue(), '')
        self.assertIn('SMOKE_DOM_FAILED', error.getvalue())
        self.assert_released(self.sessions[0])

    def test_process_probe_handles_running_absent_failed_and_timed_out(self):
        for code, expected in ((0, False), (10, True)):
            with patch.object(self.smoke.subprocess, 'run', return_value=SimpleNamespace(returncode=code)):
                self.assertIs(self.real_probe(), expected)
        with patch.object(self.smoke.subprocess, 'run', return_value=SimpleNamespace(returncode=1)):
            with self.assertRaisesRegex(self.smoke.SmokeError, 'BROWSER_PROCESS_CHECK_FAILED'):
                self.real_probe()
        with patch.object(self.smoke.subprocess, 'run', side_effect=subprocess.TimeoutExpired('probe', 15)):
            with self.assertRaisesRegex(self.smoke.SmokeError, 'BROWSER_PROCESS_CHECK_FAILED'):
                self.real_probe()


@unittest.skipUnless(os.name == 'nt' and POWERSHELL, 'Requires installed Windows PowerShell')
class SmokeLauncherTests(unittest.TestCase):
    """Stub project modules validate dispatch; they never import a real driver."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.project = self.base / 'source'
        flow = self.project / 'app' / 'flow'
        flow.mkdir(parents=True)
        (flow.parent / '__init__.py').write_text('', encoding='utf-8')
        (flow / '__init__.py').write_text('', encoding='utf-8')
        (flow / 'browser_session.py').write_text(
            'import os\nfrom pathlib import Path\nfrom types import SimpleNamespace\n'
            'class SessionConfig:\n'
            ' @staticmethod\n'
            ' def from_environment(name):\n'
            '  return SimpleNamespace(temporary_path=Path(os.environ["SUNNY_SESSION_ROOT"])/"temp")\n', encoding='utf-8')
        (flow / 'sandbox_smoke.py').write_text(
            'import json,os,sys\nprint(json.dumps(sys.argv[1:]))\n'
            'sys.exit(int(os.environ.get("SUNNY_TEST_EXIT_CODE","0")))\n', encoding='utf-8')
        self.chrome = self.base / 'chrome.exe'
        self.chrome.write_bytes(b'not executable')
        self.local = self.base / 'local'
        self.local.mkdir()
        self.root = self.local / 'SunnyAIReels'
        self.parameters = dict(ProjectRoot=str(self.project), PythonExecutable=sys.executable,
                               PackagesRoot=str(Path(sys.executable).resolve().parents[1] / 'Lib' / 'site-packages'),
                               ChromiumExecutable=str(self.chrome), SessionRoot=str(self.root))
        self.environment = dict(os.environ, USERNAME='WDAGUtilityAccount', LOCALAPPDATA=str(self.local),
                                SUNNY_TEST_SCRIPT=str(SCRIPT), SUNNY_TEST_BROWSER='0', SUNNY_TEST_EXIT_CODE='0')

    def run_script(self, **options):
        parameters = dict(self.parameters, **options)
        code = '''
function global:Get-Process { if ($env:SUNNY_TEST_BROWSER -eq '1') { 'synthetic_browser' } }
$parameters = @{}
($env:SUNNY_TEST_PARAMETERS | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $parameters[$_.Name] = $_.Value }
& $env:SUNNY_TEST_SCRIPT @parameters
exit $LASTEXITCODE
'''
        result = subprocess.run([POWERSHELL, '-NoProfile', '-NonInteractive', '-Command', code],
                                env=dict(self.environment, SUNNY_TEST_PARAMETERS=json.dumps(parameters)),
                                capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=40)
        self.assertFalse(self.root.exists(), 'Stub smoke must not create session storage')
        return result

    def test_smoke_without_approval_is_denied(self):
        result = self.run_script(SmokeTest=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('BROWSER_LAUNCH_APPROVAL_REQUIRED', result.stdout + result.stderr)

    def test_smoke_and_blank_are_mutually_exclusive(self):
        result = self.run_script(SmokeTest=True, OpenBlank=True, ApproveBrowserLaunch=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('SESSION_MODE_CONFLICT', result.stdout + result.stderr)

    def test_smoke_refuses_existing_browser_before_python(self):
        self.environment['SUNNY_TEST_BROWSER'] = '1'
        result = self.run_script(SmokeTest=True, ApproveBrowserLaunch=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('BROWSER_ALREADY_RUNNING', result.stdout + result.stderr)

    def test_smoke_dispatches_only_explicit_approval_flags(self):
        result = self.run_script(SmokeTest=True, ApproveBrowserLaunch=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout), ['--smoke-test', '--approve-browser-launch'])

    def test_smoke_propagates_child_failure(self):
        self.environment['SUNNY_TEST_EXIT_CODE'] = '7'
        result = self.run_script(SmokeTest=True, ApproveBrowserLaunch=True)
        self.assertEqual(result.returncode, 7, result.stdout + result.stderr)

    def test_smoke_does_not_accept_a_reusable_profile_name(self):
        result = self.run_script(SmokeTest=True, ApproveBrowserLaunch=True, ProfileName='sunny_blank_001')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('SMOKE_PROFILE_NAME_AUTOMATIC', result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
