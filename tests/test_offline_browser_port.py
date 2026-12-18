"""Offline port contracts using real session/locks and a fake DOM/runtime only."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import date
from io import StringIO
import importlib
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from app.flow.browser_session import BrowserSession, SessionConfig
from app.flow.browser_port import BrowserPort, BrowserBlocked, RemoteAsset
from app.flow.adapter import SubmissionUnknown
from app.flow.policy import check_backend, PolicyBlocked
from app.flow.models import TaskSpec
from app.flow.state_store import file_lock


class OfflinePortTests(unittest.TestCase):
    def setUp(self):
        self.module = importlib.import_module('app.flow.offline_browser_port')
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.base = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.local = self.base / 'local'
        self.local.mkdir()
        self.root = self.local / 'SunnyAIReels'
        self.chrome = self.base / 'browser' / 'chrome.exe'
        self.chrome.parent.mkdir()
        self.chrome.write_bytes(b'not executable')
        self.stack.enter_context(patch.dict(os.environ, {
            'USERNAME': 'WDAGUtilityAccount', 'LOCALAPPDATA': str(self.local),
            'SUNNY_SESSION_ROOT': str(self.root), 'SUNNY_CHROMIUM_EXECUTABLE': str(self.chrome),
            'TEMP': str(self.root / 'temp'), 'TMP': str(self.root / 'temp'),
            'TMPDIR': str(self.root / 'temp'), 'PYTHONPATH': '',
        }))
        self.stack.enter_context(patch('app.flow.browser_session._start_runtime', side_effect=AssertionError('NO_REAL_DRIVER')))
        for name in ('socket.socket', 'socket.create_connection', 'socket.getaddrinfo', 'urllib.request.urlopen'):
            self.stack.enter_context(patch(name, side_effect=AssertionError('NO_NETWORK')))
        self.sessions = []
        self.addCleanup(self.close_sessions)
        self.payload = self.module.SyntheticPrompt('Synthetic fixture prompt', 'no external resources')
        self.other = self.module.SyntheticPrompt('Another synthetic fixture', 'no external resources')
        self.clicks = 0
        self.page = self.make_page()
        self.context = Mock()
        self.context.new_page.side_effect = lambda: self.page
        self.runtime = SimpleNamespace(chromium=Mock(), stop=Mock())
        self.runtime.chromium.launch_persistent_context.return_value = self.context

    def close_sessions(self):
        if hasattr(self, 'runtime'):
            self.runtime.stop.side_effect = None
            self.context.close.side_effect = None
        for session in self.sessions:
            session.close()

    def make_page(self):
        owner = self
        class Page:
            url = 'about:blank'
            initialized = False
            token = None
            project = None
            altered = False
            wrong_input = False
            lose_ack = False
            before_click = None

            def __init__(page):
                page.jobs, page.values, page.prepared = {}, {}, None
                page.visits = []

            def goto(page, url, **kwargs):
                page.visits.append(url)
                if url != 'about:blank':
                    raise AssertionError('EXTERNAL_URL')

            def set_content(page, html, **kwargs):
                if html != owner.module.FIXTURE_HTML:
                    raise AssertionError('NON_FIXED_HTML')
                page.initialized = True

            def evaluate(page, script, arg=None):
                if script == owner.module.BLANK_JS:
                    return not page.initialized
                if script == owner.module.GUARD_JS:
                    return (page.initialized and not page.altered and page.token == arg['token']
                            and page.project == arg['project_id'])
                if script != owner.module.CALL_JS:
                    raise AssertionError('UNEXPECTED_JAVASCRIPT')
                action, data = arg['action'], arg['data']
                if action == 'bind':
                    page.token, page.project = data['token'], data['project_id']
                    return True
                if action == 'prepare':
                    page.prepared = dict(data)
                    return True
                if action == 'count':
                    return len(page.jobs)
                if action == 'read':
                    value = page.jobs.get(data['remote_job_id'])
                    return dict(value) if value is not None else None
                if action == 'advance':
                    row = page.jobs[data['remote_job_id']]
                    row['status'] = data['status']
                    row['asset_id'] = data.get('asset_id')
                    row['result_sha256'] = data.get('result_sha256')
                    return True
                raise AssertionError('UNKNOWN_ACTION')

            def locator(page, selector):
                class Locator:
                    def fill(locator, value, **kwargs):
                        page.values[selector] = value
                    def input_value(locator, **kwargs):
                        return 'wrong' if page.wrong_input else page.values.get(selector, '')
                    def click(locator, **kwargs):
                        if selector != '#offline-submit':
                            raise AssertionError('UNEXPECTED_CLICK')
                        if page.before_click:
                            page.before_click()
                        data = page.prepared
                        if not data or page.values['#offline-prompt'] != data['prompt'] or page.values['#offline-negative'] != data['negative_prompt']:
                            raise AssertionError('PROMPT_NOT_VERIFIED')
                        if any(row['operation_key'] == data['operation_key'] or row['input_key'] == data['input_key'] for row in page.jobs.values()):
                            raise AssertionError('DUPLICATE_DOM_SUBMISSION')
                        owner.clicks += 1
                        page.jobs[data['remote_job_id']] = {
                            name: data[name] for name in ('operation_key','input_key','project_id','remote_job_id','prompt_hash')}
                        page.jobs[data['remote_job_id']].update(status='submitted', asset_id=None, result_sha256=None)
                        page.prepared = None
                        if page.lose_ack:
                            raise RuntimeError('synthetic acknowledgement lost')
                return Locator()
        return Page()

    def new_session(self):
        config = SessionConfig.from_environment('port_' + uuid4().hex)
        session = BrowserSession(config, runtime_factory=lambda: self.runtime)
        self.sessions.append(session)
        return session

    def port(self):
        if self.page.initialized:
            self.page = self.make_page()  # A new BrowserSession owns a fresh blank page.
        session = self.new_session()
        session.start(approved=True)
        port = self.module.OfflineBrowserPort(session, [self.payload, self.other])
        port.initialize()
        return port

    def task(self, payload=None, **changes):
        payload = payload or self.payload
        task = TaskSpec('task_' + uuid4().hex, date.today().isoformat(), 1, payload.sha256,
                        (self.module.FIXTURE_REFERENCE_HASH,), self.module.FIXTURE_SETTINGS,
                        project_id=self.module.PROJECT_ID)
        return replace(task, **changes)

    def complete(self, port, key='operation_1'):
        submitted = port.submit(self.task(), key)
        self.assertEqual(submitted.status, 'submitted')
        port.advance_operation(submitted.remote_job_id, 'generating')
        return port.advance_operation(submitted.remote_job_id, 'completed')

    def test_contract_constructor_does_not_start_or_write(self):
        session = self.new_session()
        port = self.module.OfflineBrowserPort(session, [self.payload])
        self.assertIsInstance(port, BrowserPort)
        self.assertIs(port.offline, True)
        self.assertFalse(port.session_active())
        self.assertFalse(port.is_logged_in())
        self.assertFalse(self.root.exists())
        with self.assertRaises(BrowserBlocked): port.initialize()

    def test_connects_session_fixed_html_and_never_claims_login(self):
        port = self.port()
        self.assertTrue(port.session_active())
        self.assertTrue(port.project_exists(self.module.PROJECT_ID))
        self.assertFalse(port.project_exists('real_project'))
        self.assertFalse(port.is_logged_in())
        self.assertFalse(self.sessions[0].is_logged_in())
        with patch.object(self.sessions[0], 'is_logged_in', return_value=True):
            self.assertFalse(port.is_logged_in())
        self.assertEqual(self.page.visits, ['about:blank'])

    def test_prompt_hash_and_synthetic_flag_validation(self):
        import hashlib
        self.assertEqual(self.payload.sha256, hashlib.sha256(b'Synthetic fixture prompt\nno external resources').hexdigest())
        with self.assertRaises(ValueError): self.module.SyntheticPrompt('x', '', synthetic_only=False)
        with self.assertRaises(ValueError): self.module.SyntheticPrompt(Path('private.txt'), '')
        port = self.port()
        with self.assertRaisesRegex(BrowserBlocked, 'PROMPT_HASH_MISMATCH'):
            port.submit(self.task(prompt_hash='0' * 64), 'wrong_prompt')
        self.assertEqual(self.clicks, 0)

    def test_intent_is_durable_before_prompt_click(self):
        port = self.port()
        task = self.task()
        def inspect_intent():
            document = json.loads(port.journal_path.read_text(encoding='utf-8'))
            self.assertEqual(document['operations']['operation_1']['state'], 'intent')
            self.assertEqual(document['operations']['operation_1']['input_key'], task.input_key)
            self.assertEqual(self.clicks, 0)
        self.page.before_click = inspect_intent
        result = port.submit(task, 'operation_1')
        self.assertEqual(result.input_key, task.input_key)
        self.assertEqual(self.page.values['#offline-prompt'], self.payload.prompt)
        self.assertNotIn(self.payload.prompt, port.journal_path.read_text(encoding='utf-8'))

    def test_readback_failure_blocks_click_and_later_resubmit(self):
        port = self.port()
        self.page.wrong_input = True
        task = self.task()
        with self.assertRaises(SubmissionUnknown): port.submit(task, 'operation_1')
        self.assertEqual(self.clicks, 0)
        self.page.wrong_input = False
        with self.assertRaises(SubmissionUnknown): port.submit(task, 'operation_1')
        self.assertEqual(self.clicks, 0)

    def test_prompt_binding_is_rechecked_before_intent(self):
        port = self.port()
        # An accidental replacement in the prompt registry must not let an old
        # task hash authorize different plaintext.
        with patch.object(port, '_prompts', {self.payload.sha256: self.other}):
            with self.assertRaisesRegex(BrowserBlocked, 'PROMPT_HASH_MISMATCH'):
                port.submit(self.task(), 'operation_1')
        self.assertEqual(self.clicks, 0)
        self.assertEqual(json.loads(port.journal_path.read_text(encoding='utf-8'))['operations'], {})

    def test_uncertain_intent_remains_blocked_after_new_session(self):
        port = self.port()
        task = self.task()
        self.page.lose_ack = True
        with self.assertRaises(SubmissionUnknown): port.submit(task, 'operation_1')
        port.close()
        self.page = self.make_page()
        restarted = self.port()
        with self.assertRaises(SubmissionUnknown): restarted.submit(task, 'operation_1')
        self.assertEqual(self.clicks, 1)
        self.assertEqual(len(self.page.jobs), 0)

    def test_shared_native_journal_lock_prevents_concurrent_submission(self):
        port = self.port()
        with file_lock(port.directory / 'journal.lock', root=self.root):
            with self.assertRaisesRegex(BrowserBlocked, 'OFFLINE_PORT_BUSY'):
                port.submit(self.task(), 'operation_1')
        self.assertEqual(self.clicks, 0)

    def test_duplicate_key_input_and_mismatched_key_are_refused(self):
        port = self.port()
        task = self.task()
        port.submit(task, 'operation_1')
        with self.assertRaises(BrowserBlocked): port.submit(task, 'operation_1')
        with self.assertRaises(BrowserBlocked): port.submit(replace(task, job_id='another_task'), 'operation_2')
        with self.assertRaises(BrowserBlocked): port.submit(self.task(self.other), 'operation_1')
        self.assertEqual(self.clicks, 1)

    def test_lost_ack_is_reconciled_without_resubmission(self):
        port = self.port()
        task = self.task()
        self.page.lose_ack = True
        with self.assertRaises(SubmissionUnknown): port.submit(task, 'operation_1')
        self.page.lose_ack = False
        with self.assertRaises(SubmissionUnknown): port.submit(task, 'operation_1')
        operation = port.find_operation(task.project_id, 'operation_1', task.input_key)
        self.assertEqual(operation.status, 'submitted')
        with self.assertRaises(BrowserBlocked): port.submit(task, 'operation_1')
        self.assertEqual(self.clicks, 1)

    def test_restart_missing_dom_preserves_persistent_barrier(self):
        port = self.port()
        task = self.task()
        port.submit(task, 'operation_1')
        port.close()
        self.page = self.make_page()
        restarted = self.port()
        with self.assertRaises(BrowserBlocked): restarted.submit(task, 'operation_1')
        self.assertIsNone(restarted.find_operation(task.project_id, 'operation_1', task.input_key))
        with self.assertRaises(SubmissionUnknown): restarted.submit(task, 'operation_1')
        with self.assertRaises(BrowserBlocked): restarted.submit(task, 'operation_2')
        self.assertEqual(len(self.page.jobs), 0)
        self.assertEqual(self.clicks, 1)

    def test_corrupt_or_missing_journal_fails_closed(self):
        for missing in (False, True):
            with self.subTest(missing=missing):
                port = self.port()
                if missing: port.journal_path.unlink()
                else: port.journal_path.write_text('{broken', encoding='utf-8')
                with self.assertRaises(BrowserBlocked): port.submit(self.task(), 'operation_1')
                self.assertEqual(self.clicks, 0)
                # Restore only this synthetic fixture for the second subtest.
                if not missing: port.journal_path.write_text(json.dumps({'version':self.module.JOURNAL_VERSION,'offline':True,'project_id':self.module.PROJECT_ID,'operations':{}}), encoding='utf-8')

    def test_intent_save_failure_never_clicks(self):
        port = self.port()
        with patch.object(port, '_save', side_effect=BrowserBlocked('OFFLINE_JOURNAL_WRITE_FAILED')):
            with self.assertRaises(BrowserBlocked): port.submit(self.task(), 'operation_1')
        self.assertEqual(self.clicks, 0)

    def test_atomic_replace_failure_preserves_old_record_and_never_clicks(self):
        port = self.port()
        before = port.journal_path.read_bytes()
        with patch.object(self.module.os, 'replace', side_effect=OSError('synthetic storage failure')):
            with self.assertRaisesRegex(BrowserBlocked, 'JOURNAL_WRITE_FAILED'):
                port.submit(self.task(), 'operation_1')
        self.assertEqual(port.journal_path.read_bytes(), before)
        self.assertEqual(self.clicks, 0)
        self.assertEqual(list(port.directory.glob('.journal-*')), [])

    def test_final_save_failure_still_prevents_repetition(self):
        port = self.port()
        original = port._save
        calls = []
        def save(document):
            calls.append(True)
            if len(calls) == 1: return original(document)
            raise BrowserBlocked('OFFLINE_JOURNAL_WRITE_FAILED')
        task = self.task()
        with patch.object(port, '_save', save):
            with self.assertRaises(SubmissionUnknown): port.submit(task, 'operation_1')
        with self.assertRaises(SubmissionUnknown): port.submit(task, 'operation_1')
        self.assertEqual(self.clicks, 1)

    def test_explicit_states_result_identity_and_fixture_integrity(self):
        port = self.port()
        operation = self.complete(port)
        self.assertEqual(operation.status, 'completed')
        self.assertEqual(port.get_operation(operation.remote_job_id), operation)
        asset = port.get_asset(operation.asset_id)
        self.assertIsInstance(asset, RemoteAsset)
        self.assertEqual(asset.remote_job_id, operation.remote_job_id)
        output = self.sessions[-1].config.temporary_path / 'result.png'
        port.download(asset, output)
        self.assertEqual(output.read_bytes(), self.module.FIXTURE_PNG)
        with self.assertRaises(BrowserBlocked): port.advance_operation(operation.remote_job_id, 'generating')
        with self.assertRaises(BrowserBlocked): port.download(asset, output)

    def test_result_tampering_is_rejected_and_marks_unknown(self):
        port = self.port()
        operation = self.complete(port)
        self.page.jobs[operation.remote_job_id]['result_sha256'] = '0' * 64
        with self.assertRaises(SubmissionUnknown): port.get_asset(operation.asset_id)
        task = self.task()
        with self.assertRaises(SubmissionUnknown): port.submit(task, 'operation_1')

    def test_failed_state_is_terminal_and_lookup_identity_is_exact(self):
        port = self.port()
        task = self.task()
        operation = port.submit(task, 'operation_1')
        failed = port.advance_operation(operation.remote_job_id, 'failed')
        self.assertEqual(failed.status, 'failed')
        self.assertIsNone(failed.asset_id)
        with self.assertRaises(BrowserBlocked): port.advance_operation(operation.remote_job_id, 'generating')
        with self.assertRaises(BrowserBlocked): port.find_operation('real_project', 'operation_1', task.input_key)
        with self.assertRaises(BrowserBlocked): port.find_operation(task.project_id, 'operation_1', '0' * 64)
        self.assertEqual(self.clicks, 1)

    def test_last_confirmed_state_survives_uncertainty_and_rejects_stale_dom(self):
        for target, payload in (('generating', self.payload), ('failed', self.other)):
            with self.subTest(target=target):
                port = self.port()
                operation = port.submit(self.task(payload), 'history_' + target)
                port.advance_operation(operation.remote_job_id, target)
                old = self.page.jobs.pop(operation.remote_job_id)
                with self.assertRaises(SubmissionUnknown): port.get_operation(operation.remote_job_id)
                self.page.jobs[operation.remote_job_id] = dict(old, status='submitted')
                with self.assertRaises(SubmissionUnknown): port.get_operation(operation.remote_job_id)

    def test_mismatched_asset_and_readonly_destination_are_refused(self):
        port = self.port()
        operation = self.complete(port)
        asset = port.get_asset(operation.asset_id)
        with self.assertRaises(BrowserBlocked): port.download(replace(asset, remote_job_id='wrong_job'), self.root / 'temp/x.png')
        readonly_fixture = self.base / 'shared_source' / 'output.png'
        with self.assertRaises(BrowserBlocked): port.download(asset, readonly_fixture)
        self.assertFalse(readonly_fixture.exists())

    def test_user_media_real_settings_and_unsafe_keys_are_refused(self):
        port = self.port()
        tasks = [self.task(contains_personal_media=True), self.task(reference_hashes=('a' * 64,)),
                 self.task(settings=replace(self.module.FIXTURE_SETTINGS, model='real_model'))]
        for task in tasks:
            with self.assertRaises(BrowserBlocked): port.submit(task, 'operation_1')
        with self.assertRaises(BrowserBlocked): port.submit(self.task(), '../escape')
        self.assertEqual(self.clicks, 0)

    def test_page_navigation_or_csp_changes_prevent_operations(self):
        port = self.port()
        self.page.url = 'https://not-accessed.invalid/'
        with self.assertRaises(BrowserBlocked): port.submit(self.task(), 'operation_1')
        self.page.url = 'about:blank'
        self.page.altered = True
        with self.assertRaises(BrowserBlocked): port.submit(self.task(), 'operation_1')
        self.assertEqual(self.clicks, 0)

    def test_network_routes_credentials_and_engine_policy_unchanged(self):
        port = self.port()
        task = self.task()
        port.submit(task, 'operation_1')
        self.context.route.assert_called_once()
        route = Mock()
        self.context.route.call_args.args[1](route)
        route.abort.assert_called_once()
        self.assertTrue(self.sessions[-1].config.launch_settings()['offline'])
        self.assertIn("connect-src 'none'", self.module.CSP)
        self.context.cookies.assert_not_called()
        self.context.storage_state.assert_not_called()
        self.assertFalse(port.is_logged_in())
        with self.assertRaisesRegex(PolicyBlocked, 'LIVE_FLOW_DISABLED'): check_backend(port, task)

    def test_close_releases_actual_profile_lock_and_is_idempotent(self):
        port = self.port()
        session = self.sessions[-1]
        port.close()
        port.close()
        self.assertFalse(port.session_active())
        self.assertFalse(port.is_logged_in())
        with file_lock(session.config.lock_path, root=self.root): pass
        self.runtime.stop.assert_called_once()

    def test_port_runner_uses_fake_runtime_and_cleans_after_success_or_failure(self):
        runner = importlib.import_module('app.flow.sandbox_port_check')
        def factory(config):
            session = BrowserSession(config, runtime_factory=lambda: self.runtime)
            self.sessions.append(session)
            return session
        with patch.object(runner, 'BrowserSession', side_effect=factory), patch.object(runner, '_browser_running', return_value=False):
            result = runner.run_port_check(approved=True)
        self.assertIn('UNCERTAIN_NO_RESUBMIT_OK', result['checks'])
        self.assertFalse(self.sessions[-1].session_active())
        with file_lock(self.sessions[-1].config.lock_path, root=self.root): pass
        self.page = self.make_page()
        with patch.object(runner, 'BrowserSession', side_effect=factory), patch.object(runner, '_browser_running', return_value=False), \
                patch.object(self.page, 'set_content', side_effect=RuntimeError('synthetic initialization failure')):
            with self.assertRaises(BrowserBlocked): runner.run_port_check(approved=True)
        self.assertFalse(self.sessions[-1].session_active())
        with file_lock(self.sessions[-1].config.lock_path, root=self.root): pass

    def test_port_runner_requires_flags_approval_and_no_existing_browser(self):
        runner = importlib.import_module('app.flow.sandbox_port_check')
        with patch.object(runner, 'BrowserSession', side_effect=AssertionError('NO_BROWSER')):
            for args in ([], ['--port-test'], ['--approve-browser-launch']):
                with redirect_stderr(StringIO()): self.assertEqual(runner.main(args), 1)
            with patch.object(runner, '_browser_running', return_value=True):
                with self.assertRaises(BrowserBlocked): runner.run_port_check(approved=True)


class PortLauncherTests(unittest.TestCase):
    def setUp(self):
        from test_sandbox_smoke import SmokeLauncherTests, POWERSHELL
        if os.name != 'nt' or not POWERSHELL: self.skipTest('Requires installed Windows PowerShell')
        self.fixture = SmokeLauncherTests(methodName='runTest')
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        (self.fixture.project / 'app/flow/sandbox_port_check.py').write_text(
            'import json,os,sys\nprint(json.dumps(sys.argv[1:]))\n'
            'sys.exit(int(os.environ.get("SUNNY_TEST_EXIT_CODE","0")))\n', encoding='utf-8')

    def test_port_dispatch_and_exit_code(self):
        result = self.fixture.run_script(PortTest=True, ApproveBrowserLaunch=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout), ['--port-test', '--approve-browser-launch'])
        self.fixture.environment['SUNNY_TEST_EXIT_CODE'] = '7'
        self.assertEqual(self.fixture.run_script(PortTest=True, ApproveBrowserLaunch=True).returncode, 7)

    def test_port_approval_conflict_profile_and_existing_browser_guards(self):
        cases = [({'PortTest':True}, 'BROWSER_LAUNCH_APPROVAL_REQUIRED'),
                 ({'PortTest':True,'SmokeTest':True,'ApproveBrowserLaunch':True}, 'SESSION_MODE_CONFLICT'),
                 ({'PortTest':True,'OpenBlank':True,'ApproveBrowserLaunch':True}, 'SESSION_MODE_CONFLICT'),
                 ({'PortTest':True,'ApproveBrowserLaunch':True,'ProfileName':'old_profile'}, 'PORT_PROFILE_NAME_AUTOMATIC')]
        for options, code in cases:
            with self.subTest(code=code):
                result = self.fixture.run_script(**options)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(code, result.stdout + result.stderr)
        self.fixture.environment['SUNNY_TEST_BROWSER'] = '1'
        result = self.fixture.run_script(PortTest=True, ApproveBrowserLaunch=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('BROWSER_ALREADY_RUNNING', result.stdout + result.stderr)


if __name__ == '__main__': unittest.main()
