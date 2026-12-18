"""Failure diagnostic tests with injected unit drivers, never real Chromium."""
from dataclasses import replace
import json
import os
from pathlib import Path
from unittest.mock import Mock, patch
import unittest

import test_playwright_runtime as fixtures
from app.flow import playwright_runtime_failures as checks
from app.flow.playwright_runtime import LocalRuntimeError


class FailureChecksTests(unittest.TestCase):
    def setUp(self):
        self.c = fixtures.RuntimeTests()
        self.c.setUp()
        self.addCleanup(self.c.doCleanups)

    def run_case(self, name):
        work = self.c.base/'case'
        work.mkdir()
        def factory():
            driver = Mock()
            context = fixtures.Context()
            context.page.close = lambda: setattr(context.page, 'closed', True)
            def screenshot(**kwargs):
                if context.page.closed:
                    raise RuntimeError('target closed')
                return fixtures.png()
            context.page.screenshot = screenshot
            driver.chromium.launch_persistent_context.return_value = context
            def launch(*args, **kwargs):
                if Path(kwargs['executable_path']).read_bytes() == checks.INVALID_EXECUTABLE:
                    raise RuntimeError('invalid executable')
                return context
            driver.chromium.launch_persistent_context.side_effect = launch
            return driver
        def terminate(runtime):
            runtime._context.closed = True
            runtime._context.page.closed = True
            runtime._context.events['close']()
            return 123
        return checks._run_case(name, self.c.config, work,
            driver_factory=factory, terminate=terminate)

    def test_each_fault_cleans_and_recovers_with_prepared_records(self):
        # Each case gets independent stores, then recovers the SAME job with a new profile.
        parent = self.c.base
        for name in ('launch_failure', 'process_terminated', 'page_exception',
                     'screenshot_failure', 'context_close_failure', 'driver_stop_failure'):
            with self.subTest(name=name):
                self.c.base = parent/name
                self.c.base.mkdir()
                self.c.config = replace(self.c.config, session_root=self.c.base/'session')
                result = self.run_case(name)
                self.assertEqual(result['case'], name)
                self.assertEqual(result['status'], 'passed')
                self.assertTrue(result['job_lock_released'])
                self.assertTrue(result['session_lock_released'])
                self.assertTrue(result['profile_lock_released'])
                self.assertTrue(result['records_unchanged'])
                self.assertTrue(result['recovery_ok'])
                self.assertEqual(result['record_state'], 'prepared')
                self.assertNotEqual(result['profile'], result['recovery_profile'])
                if name in ('context_close_failure', 'driver_stop_failure'):
                    self.assertTrue(result['ownership_retained_during_cleanup_failure'])

    def test_host_cli_rejects_before_any_real_driver_or_writes(self):
        with patch.dict(os.environ, {'USERNAME': 'ordinary_host_user'}), \
             patch.object(checks, '_run_case', side_effect=AssertionError('case')):
            self.assertEqual(checks.main([]), 1)
            self.assertEqual(checks.main(['--failure-tests']), 1)
            self.assertEqual(checks.main(['--failure-tests', '--approve-browser-launch']), 1)

    def test_invalid_case_is_rejected_before_writes(self):
        target = self.c.base/'absent'
        with self.assertRaises(LocalRuntimeError):
            checks._run_case('unknown', self.c.config, target)
        self.assertFalse(target.exists())

    def test_process_termination_refuses_host(self):
        with patch.dict(os.environ, {'USERNAME': 'ordinary_host_user'}):
            with self.assertRaisesRegex(LocalRuntimeError, 'SANDBOX_REQUIRED'):
                checks._terminate_owned_browser(self.c.runtime)

    def test_unexpected_fault_stops_suite_without_fabricated_pass(self):
        with patch.dict(os.environ, {'USERNAME': 'WDAGUtilityAccount',
                'SUNNY_SESSION_ROOT': str(self.c.config.session_root),
                'SUNNY_CHROMIUM_EXECUTABLE': str(self.c.config.executable_path)}), \
             patch.object(checks, '_sandbox_guard'), \
             patch.object(checks, '_run_case', side_effect=LocalRuntimeError('FAILURE_CHECK_TEST_FAILURE')) as case:
            result = checks.run_suite(approved=True)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['results'], [])
        self.assertEqual(result['failed_case'], 'launch_failure')
        self.assertEqual(result['code'], 'FAILURE_CHECK_TEST_FAILURE')
        self.assertEqual(case.call_count, 1)

    def test_network_guard_denial_precedes_case_directories(self):
        root = self.c.base/'guard_denied'
        with patch.dict(os.environ, {'USERNAME': 'WDAGUtilityAccount',
                'SUNNY_SESSION_ROOT': str(root),
                'SUNNY_CHROMIUM_EXECUTABLE': str(self.c.config.executable_path)}), \
             patch.object(checks, '_sandbox_guard', side_effect=LocalRuntimeError('LOCAL_RUNTIME_NETWORK_NOT_DISABLED')), \
             patch.object(checks, '_run_case') as case:
            with self.assertRaisesRegex(LocalRuntimeError, 'NETWORK_NOT_DISABLED'):
                checks.run_suite(approved=True)
        case.assert_not_called()
        self.assertFalse(root.exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows process handle contract')
    def test_killer_checks_open_handle_identity_and_always_closes_it(self):
        kernel = Mock()
        kernel.OpenProcess.return_value = 1234
        kernel.WaitForSingleObject.return_value = 0
        def get_times(handle, created, *other):
            created._obj.dwHighDateTime = 0
            created._obj.dwLowDateTime = 1000000
            return 1
        def image_name(handle, flags, image, length):
            image.value = str(self.c.config.executable_path)
            return 1
        kernel.GetProcessTimes.side_effect = get_times
        kernel.QueryFullProcessImageNameW.side_effect = image_name
        query = Mock(returncode=0, stdout=b'[{"pid":123,"created":"1000000"}]')
        with patch.dict(os.environ, {'USERNAME': 'WDAGUtilityAccount'}), \
             patch.object(checks.subprocess, 'run', return_value=query), \
             patch('ctypes.WinDLL', return_value=kernel):
            self.assertEqual(checks._terminate_owned_browser(self.c.runtime), 123)
            kernel.TerminateProcess.assert_called_once_with(1234, 31)
            kernel.CloseHandle.assert_called_once_with(1234)
            kernel.reset_mock()
            query.stdout = b'[{"pid":123,"created":"2000000"}]'
            with self.assertRaisesRegex(LocalRuntimeError, 'IDENTITY_FAILED'):
                checks._terminate_owned_browser(self.c.runtime)
            kernel.TerminateProcess.assert_not_called()
            kernel.CloseHandle.assert_called_once_with(1234)

    @unittest.skipUnless(os.name == 'nt', 'Windows process query contract')
    def test_ambiguous_process_query_never_opens_or_kills_process(self):
        with patch.dict(os.environ, {'USERNAME': 'WDAGUtilityAccount'}), \
             patch.object(checks.subprocess, 'run', return_value=Mock(returncode=0, stdout=b'[]')), \
             patch('ctypes.WinDLL') as kernel:
            with self.assertRaisesRegex(LocalRuntimeError, 'PROCESS_NOT_UNIQUE'):
                checks._terminate_owned_browser(self.c.runtime)
        kernel.assert_not_called()


if __name__ == '__main__':
    unittest.main()
