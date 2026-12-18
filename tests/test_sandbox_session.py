"""Confined Sandbox session regression checks. No real browser is started."""

from contextlib import ExitStack, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from app.flow import browser_session as module
from app.flow import state_store
from app.planner.reel_plan import JOBS_ROOT


class SandboxSessionTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.base = Path(self.stack.enter_context(tempfile.TemporaryDirectory(dir=JOBS_ROOT)))
        self.local = self.base / 'local'
        self.root = self.local / 'SunnyAIReels'
        self.chrome = self.base / 'shared_browser' / 'chrome.exe'
        self.chrome.parent.mkdir()
        self.chrome.write_bytes(b'synthetic non-executable fixture')
        self.stack.enter_context(patch.object(module, 'PROJECT_ROOT', self.base / 'shared_source'))
        self.environment = {
            'USERNAME': 'WDAGUtilityAccount', 'LOCALAPPDATA': str(self.local),
            'SUNNY_SESSION_ROOT': str(self.root), 'SUNNY_CHROMIUM_EXECUTABLE': str(self.chrome),
            'TEMP': str(self.root / 'temp'), 'TMP': str(self.root / 'temp'), 'TMPDIR': str(self.root / 'temp'),
        }
        self.stack.enter_context(patch.dict(os.environ, self.environment))
        for name in ('socket.socket', 'socket.create_connection', 'socket.getaddrinfo', 'urllib.request.urlopen'):
            self.stack.enter_context(patch(name, side_effect=AssertionError('NO_NETWORK')))

    def config(self):
        return module.SessionConfig.from_environment('sandbox_test')

    def test_prepare_is_read_only_and_preserves_global_jobs_root(self):
        previous = module.JOBS_ROOT
        with patch.object(module, '_start_runtime', side_effect=AssertionError('NO_DRIVER')):
            session = module.BrowserSession(self.config())
            result = session.prepare()
        self.assertEqual(module.JOBS_ROOT, previous)
        self.assertEqual(result['profile_root'], 'sandbox_local')
        self.assertEqual(Path(result['profile_path']), self.root / 'profiles' / 'sandbox_test')
        self.assertEqual(Path(result['lock_path']), self.root / 'locks' / 'sandbox_test.lock')
        self.assertEqual(Path(result['temporary_path']), self.root / 'temp')
        self.assertFalse(self.root.exists())
        self.assertFalse(result['browser_started'])

    def test_executable_is_explicit_and_offline_options_stay_enabled(self):
        options = self.config().launch_settings()
        self.assertEqual(options['executable_path'], str(self.chrome))
        self.assertIs(options['offline'], True)
        self.assertIs(options['accept_downloads'], False)
        self.assertEqual(options['service_workers'], 'block')

    def test_no_environment_preserves_default_configuration(self):
        with patch.dict(os.environ, {'SUNNY_SESSION_ROOT': '', 'SUNNY_CHROMIUM_EXECUTABLE': ''}):
            config = self.config()
            self.assertEqual(config.profile_path, module.PROFILES_ROOT / 'sandbox_test')
            self.assertNotIn('executable_path', config.launch_settings())

    def test_partial_environment_is_rejected(self):
        for variable in ('SUNNY_SESSION_ROOT', 'SUNNY_CHROMIUM_EXECUTABLE'):
            with self.subTest(variable=variable), patch.dict(os.environ, {variable: ''}):
                with self.assertRaisesRegex(ValueError, 'SESSION_ENVIRONMENT_INCOMPLETE'):
                    self.config()

    def test_host_identity_is_rejected(self):
        with patch.dict(os.environ, {'USERNAME': 'host_user'}):
            with self.assertRaisesRegex(ValueError, 'SANDBOX_SESSION_REQUIRED'):
                self.config()
        self.assertFalse(self.root.exists())

    def test_relative_unc_parent_escape_and_nonlocal_roots_are_rejected(self):
        for path in ('relative', r'\\server\share\profile', str(self.root / '..' / 'escape'),
                     str(self.local / 'another_app'), str(self.base / 'shared_source' / 'profiles')):
            with self.subTest(path=path), patch.dict(os.environ, {'SUNNY_SESSION_ROOT': path}):
                with self.assertRaises(ValueError):
                    self.config()
        self.assertFalse(self.root.exists())

    def test_source_tree_cannot_be_local_storage(self):
        with patch.object(module, 'PROJECT_ROOT', self.local):
            with self.assertRaisesRegex(ValueError, 'SESSION_STORAGE_OVERLAPS_READ_ONLY'):
                self.config()

    def test_pythonpath_packages_cannot_be_local_storage(self):
        with patch.dict(os.environ, {'PYTHONPATH': str(self.root)}):
            with self.assertRaisesRegex(ValueError, 'SESSION_STORAGE_OVERLAPS_READ_ONLY'):
                self.config()

    def test_redirected_root_is_rejected(self):
        original = Path.resolve
        def resolve(path, *args, **kwargs):
            return self.base / 'redirected' if path == self.root else original(path, *args, **kwargs)
        with patch.object(Path, 'resolve', resolve):
            with self.assertRaisesRegex(ValueError, 'SESSION_PATH_REDIRECT_DISABLED'):
                self.config()

    def test_missing_chromium_fails_without_creating_storage(self):
        with patch.dict(os.environ, {'SUNNY_CHROMIUM_EXECUTABLE': str(self.chrome.parent / 'missing.exe')}):
            with self.assertRaisesRegex(ValueError, 'CHROMIUM_EXECUTABLE_INVALID'):
                self.config()
        self.assertFalse(self.root.exists())

    def test_temp_must_be_inside_session_root(self):
        for variable in ('TEMP', 'TMP', 'TMPDIR'):
            with self.subTest(variable=variable), patch.dict(os.environ, {variable: str(self.base)}):
                with self.assertRaisesRegex(ValueError, 'SESSION_TEMP_PATH_INVALID'):
                    self.config()

    def test_approval_denial_creates_nothing(self):
        session = module.BrowserSession(self.config(), runtime_factory=Mock(side_effect=AssertionError('NO_DRIVER')))
        for approval in (False, None, 1, 'yes'):
            with self.assertRaisesRegex(module.SessionError, 'BROWSER_LAUNCH_APPROVAL_REQUIRED'):
                session.start(approved=approval)
        self.assertFalse(self.root.exists())

    def fake_session(self):
        self.page = Mock()
        self.context = Mock()
        self.context.new_page.return_value = self.page
        self.runtime = SimpleNamespace(chromium=Mock(), stop=Mock())
        self.runtime.chromium.launch_persistent_context.return_value = self.context
        return module.BrowserSession(self.config(), runtime_factory=lambda: self.runtime)

    def test_start_writes_only_local_storage_blocks_requests_and_releases_lock(self):
        session = self.fake_session()
        writes = []
        original_open, original_mkdir = Path.open, Path.mkdir
        def open_path(path, mode='r', *args, **kwargs):
            if any(flag in mode for flag in 'wax+'):
                writes.append(path)
            return original_open(path, mode, *args, **kwargs)
        def mkdir(path, *args, **kwargs):
            writes.append(path)
            return original_mkdir(path, *args, **kwargs)
        # Make the simulated local-appdata parent first, as it exists in a guest.
        self.local.mkdir()
        with patch.object(Path, 'open', open_path), patch.object(Path, 'mkdir', mkdir):
            session.start(approved=True)
            self.addCleanup(session.close)
            self.page.goto.assert_called_once_with('about:blank', timeout=15000)
            route = Mock()
            self.context.route.call_args.args[1](route)
            route.abort.assert_called_once()
            for url in ('https://labs.google/', 'http://localhost', 'file:///secret'):
                with self.assertRaisesRegex(module.SessionError, 'REMOTE_NAVIGATION_DISABLED'):
                    session.navigate(url)
            with self.assertRaisesRegex(module.SessionError, 'FLOW_NAVIGATION_DISABLED'):
                session.open_flow()
            self.assertTrue(session.config.temporary_path.is_dir())
            with self.assertRaises(state_store.StoreBusy):
                with state_store.file_lock(session.config.lock_path, root=self.root):
                    pass
            session.close()
            with state_store.file_lock(session.config.lock_path, root=self.root):
                pass
        self.assertTrue(writes)
        self.assertTrue(all(path == self.root or path.is_relative_to(self.root) for path in writes), writes)
        self.runtime.stop.assert_called_once()
        self.context.cookies.assert_not_called()
        self.context.storage_state.assert_not_called()

    def test_existing_profile_is_never_read_or_reused(self):
        session = self.fake_session()
        session.config.profile_path.mkdir(parents=True)
        with self.assertRaisesRegex(module.SessionError, 'PROFILE_REUSE_DISABLED'):
            session.start(approved=True)
        self.runtime.chromium.launch_persistent_context.assert_not_called()

    def test_launch_failure_releases_local_lock_and_redacts_error(self):
        session = self.fake_session()
        self.runtime.chromium.launch_persistent_context.side_effect = RuntimeError('synthetic private error')
        with self.assertRaisesRegex(module.SessionError, '^BROWSER_START_FAILED$'):
            session.start(approved=True)
        with state_store.file_lock(session.config.lock_path, root=self.root):
            pass
        self.runtime.stop.assert_called_once()

    def test_scoped_lock_rejects_escape_and_default_lock_stays_jobs_confined(self):
        with self.assertRaises(ValueError):
            with state_store.file_lock(self.base / 'outside.lock', root=self.root):
                pass
        with self.assertRaises(ValueError):
            with state_store.file_lock(JOBS_ROOT.parent / 'outside.lock'):
                pass
        self.assertFalse(self.root.exists())

    def test_cli_prepare_uses_environment_without_launch(self):
        output = StringIO()
        with redirect_stdout(output), patch.object(module, '_start_runtime', side_effect=AssertionError('NO_DRIVER')):
            self.assertEqual(module.main(['prepare', '--profile-name', 'sandbox_test']), 0)
        self.assertEqual(json.loads(output.getvalue())['profile_root'], 'sandbox_local')
        self.assertFalse(self.root.exists())


if __name__ == '__main__':
    unittest.main()
