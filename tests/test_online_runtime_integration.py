"""Real Runtime contract with injected drivers only; never launches a browser."""
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
import os
from unittest.mock import Mock, patch
import unittest

import test_playwright_runtime as fixtures
from app.flow.artifacts import Artifact
from app.flow.artifact_store import ArtifactStore
from app.flow.state_store import StoreBusy, file_lock
from app.flow.online_execution_barrier import writer_guard


class OnlineRuntimeIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.c = fixtures.PortRuntimeTests()
        self.c.setUp()
        self.addCleanup(self.c.doCleanups)
        self.port = self.c.port
        self.runs = self.c.c.runs

    def assert_unlocked(self):
        with self.runs.session_lock('job_1'):
            pass
        with file_lock(self.c.cfg.lock_path, root=self.c.cfg.session_root):
            pass

    def test_runner_record_and_local_start_result_are_distinct(self):
        before = self.runs.get('job_1')
        result = self.port.start()
        self.assertTrue(result.ok, result.code)
        self.assertEqual(result.code, 'ONLINE_PORT_LOCAL_READY')
        self.assertFalse(result.simulated_only)
        self.assertTrue(result.executed)
        self.assertTrue(self.port.check_local_fixture().ok)
        self.assertTrue(self.port.close().ok)
        self.assertEqual(before, self.runs.get('job_1'))
        self.assertEqual(before.state, 'prepared')
        self.assert_unlocked()

    def test_launch_failure_stops_driver_and_releases_both_leases(self):
        self.c.driver.chromium.launch_persistent_context.side_effect = RuntimeError('private-path')
        result = self.port.start()
        self.assertEqual(result.code, 'ONLINE_PORT_LOCAL_START_FAILED')
        self.assertFalse(result.executed)
        self.assertNotIn('private', repr(result))
        self.c.driver.stop.assert_called_once()
        self.assert_unlocked()

    def test_failure_after_launch_cleans_context_driver_and_leases(self):
        self.c.ctx.route_web_socket = None
        result = self.port.start()
        self.assertFalse(result.ok)
        self.assertTrue(result.executed)
        self.assertTrue(self.c.ctx.closed)
        self.c.driver.stop.assert_called_once()
        self.assert_unlocked()

    def test_context_close_failure_keeps_ownership_until_retry(self):
        self.assertTrue(self.port.start().ok)
        with patch.object(self.c.ctx, 'close', side_effect=RuntimeError('private')):
            result = self.port.close()
            self.assertFalse(result.ok)
            self.assertEqual(result.state, 'cleanup_failed')
            with self.assertRaises(StoreBusy):
                with self.runs.session_lock('job_1'):
                    pass
            with self.assertRaises(StoreBusy):
                with file_lock(self.c.cfg.lock_path, root=self.c.cfg.session_root):
                    pass
        self.assertTrue(self.port.close().ok)
        self.assert_unlocked()

    def test_driver_stop_failure_keeps_ownership_until_retry(self):
        self.assertTrue(self.port.start().ok)
        self.c.driver.stop.side_effect = RuntimeError('private')
        try:
            self.assertEqual(self.port.close().state, 'cleanup_failed')
            self.assertTrue(self.c.ctx.closed)
            with self.assertRaises(StoreBusy):
                with self.runs.session_lock('job_1'):
                    pass
        finally:
            self.c.driver.stop.side_effect = None
        self.assertTrue(self.port.close().ok)
        self.assert_unlocked()

    def test_second_port_never_invokes_factory_while_session_owned(self):
        self.assertTrue(self.port.start().ok)
        factory = Mock(side_effect=AssertionError('duplicate launch'))
        peer = self.c.c.make_port(runtime_factory=factory)
        self.addCleanup(peer.close)
        result = peer.start()
        self.assertFalse(result.ok)
        self.assertTrue(result.retryable)
        factory.assert_not_called()
        self.assertEqual(self.c.factory.call_count, 1)

    def test_job_transition_is_locked_during_runtime_start(self):
        original = self.c.driver.chromium.launch_persistent_context.side_effect
        def launch(*args, **kwargs):
            with self.assertRaises(StoreBusy):
                self.runs.transition('job_1', 'submitted_unknown', expected_record_revision=1)
            return self.c.ctx
        self.c.driver.chromium.launch_persistent_context.side_effect = launch
        try:
            with writer_guard(self.runs.directory,'run'):
                self.assertTrue(self.port.start().ok)
        finally:
            self.c.driver.chromium.launch_persistent_context.side_effect = original
        self.assertEqual(self.runs.get('job_1').state, 'prepared')

    def test_revision_change_in_factory_blocks_driver_start(self):
        def factory():
            self.c.c.approvals.save(replace(self.c.c.grant, revision=2), expected_revision=1)
            return self.c.runtime
        self.port._factory = factory
        with writer_guard(self.runs.directory,'run'):
            result = self.port.start()
        self.assertFalse(result.ok)
        self.c.factory.assert_not_called()
        self.assert_unlocked()

    def test_expiry_before_capture_blocks_runtime_and_cleans_session(self):
        self.assertTrue(self.port.start().ok)
        self.port._clock = lambda: fixtures.fixtures.NOW + timedelta(days=2)
        self.port._preflight.clock = self.port._clock
        with patch.object(self.c.runtime, 'check_local_fixture') as capture:
            result = self.port.check_local_fixture()
        self.assertFalse(result.ok)
        self.assertEqual(result.code, 'ONLINE_APPROVAL_EXPIRED')
        capture.assert_not_called()
        self.assert_unlocked()

    def test_revocation_during_capture_denies_success_and_preserves_diagnostic(self):
        self.assertTrue(self.port.start().ok)
        def screenshot(**kwargs):
            self.c.c.approvals.revoke('approval_1', expected_revision=1)
            return fixtures.png()
        self.c.ctx.page.screenshot = screenshot
        with writer_guard(self.runs.directory,'run'):
            result = self.port.check_local_fixture()
        self.assertEqual(result.code, 'ONLINE_APPROVAL_REVOKED')
        self.assertIsNone(result.local_evidence)
        self.assertFalse(result.retryable)
        self.assertEqual(len(list(self.c.cfg.temporary_path.glob('*.png'))), 1)
        self.assert_unlocked()

    def test_busy_after_capture_is_not_retryable_and_releases_ownership(self):
        self.assertTrue(self.port.start().ok)
        captured = False
        original_capture = self.c.runtime.check_local_fixture
        original_load = self.c.c.approvals.load
        def capture():
            nonlocal captured
            evidence = original_capture()
            captured = True
            return evidence
        def load(*args, **kwargs):
            if captured:
                raise StoreBusy('private lock path')
            return original_load(*args, **kwargs)
        with patch.object(self.c.runtime, 'check_local_fixture', side_effect=capture), \
             patch.object(self.c.c.approvals, 'load', side_effect=load):
            result = self.port.check_local_fixture()
        self.assertEqual(result.code, 'ONLINE_APPROVAL_STORE_BUSY')
        self.assertFalse(result.retryable)
        self.assertTrue(result.new_port_required)
        self.assertIsNone(result.local_evidence)
        self.assertEqual(self.port.check_local_fixture().code, 'ONLINE_PORT_BLOCKED')
        self.assertEqual(len(list(self.c.cfg.temporary_path.glob('*.png'))), 1)
        self.assert_unlocked()

    def test_busy_before_capture_is_retryable_without_dispatch(self):
        self.assertTrue(self.port.start().ok)
        with patch.object(self.c.c.approvals, 'load', side_effect=StoreBusy('private')), \
             patch.object(self.c.runtime, 'check_local_fixture') as capture:
            result = self.port.check_local_fixture()
        self.assertTrue(result.retryable)
        self.assertEqual(result.state, 'active')
        capture.assert_not_called()
        self.assertTrue(self.port.check_local_fixture().ok)

    def test_png_publish_failure_cleans_resources_without_partial_files(self):
        self.assertTrue(self.port.start().ok)
        with patch('app.flow.playwright_runtime.os.link', side_effect=OSError('private')):
            result = self.port.check_local_fixture()
        self.assertEqual(result.code, 'ONLINE_PORT_LOCAL_FIXTURE_FAILED')
        self.assertEqual(list(self.c.cfg.temporary_path.iterdir()), [])
        self.assert_unlocked()

    def test_explicit_artifact_store_can_adopt_fixture_without_mutation(self):
        self.assertTrue(self.port.start().ok)
        evidence = self.port.check_local_fixture().local_evidence
        path = Path(evidence.screenshot_path)
        before = (path.read_bytes(), path.stat().st_mtime_ns)
        store = ArtifactStore(project_root=self.c.c.root, roots={},
                              sandbox_roots={'local_fixture': self.c.cfg.temporary_path})
        artifact = Artifact(1, 'fixture_1', 'local_asset_1', 'local_operation_1',
            'local_runtime_check', 'synthetic_fixture', 'local_fixture', path.name,
            evidence.sha256, evidence.size_bytes, 'image/png',
            verification={'fixed_dom': True, 'width': evidence.width, 'height': evidence.height})
        store.publish(artifact, before[0])
        manifest = store.manifest_path('local_fixture', path.name)
        initial = manifest.read_bytes()
        store.publish(artifact, before[0])
        self.assertEqual(store.load('local_fixture', path.name), artifact)
        self.assertEqual(initial, manifest.read_bytes())
        self.assertEqual(before, (path.read_bytes(), path.stat().st_mtime_ns))
        self.assertEqual(self.runs.get('job_1').state, 'prepared')

    def test_sandbox_check_entrypoint_connects_browser_only_plan_to_runtime(self):
        from app.flow import playwright_runtime_check as check
        from app.flow.online_approval_store import OnlineApprovalStore
        from app.flow.online_run_store import OnlineRunStore
        from app.flow.playwright_runtime import LocalPlaywrightRuntime
        runtimes = []
        def construct(config):
            runtime = LocalPlaywrightRuntime(config, _driver_factory=self.c.factory)
            runtimes.append(runtime)
            return runtime
        with patch.dict(os.environ, {'USERNAME': 'WDAGUtilityAccount',
                'SUNNY_SESSION_ROOT': str(self.c.cfg.session_root),
                'SUNNY_CHROMIUM_EXECUTABLE': str(self.c.cfg.executable_path)}), \
             patch.object(check, '_sandbox_guard'), \
             patch.object(check, 'LocalPlaywrightRuntime', side_effect=construct):
            result = check.run_check(approved=True)
        self.assertEqual(result['checks'],
            ['PAGE_OK', 'DOM_OK', 'PNG_OK', 'DUPLICATE_START_BLOCKED', 'CLEANUP_OK'])
        self.assertFalse(result['simulated_only'])  # Runtime contract, injected driver only.
        self.assertTrue(result['executed'])
        self.assertEqual(len(runtimes), 1)
        self.assertTrue(runtimes[0].closed)
        self.c.factory.assert_called_once()
        work = self.c.cfg.session_root/'runtime_checks'/result['profile_name']
        grant = OnlineApprovalStore(work/'approvals').load(result['profile_name'])
        self.assertTrue(grant.browser)
        for permission in ('network', 'login', 'prompt', 'upload', 'generation', 'download'):
            self.assertFalse(getattr(grant, permission))
        runs = OnlineRunStore(work/'runs')
        self.assertEqual(runs.get(result['profile_name']).state, 'prepared')
        with runs.session_lock(result['profile_name']):
            pass
        self.assertEqual(self.c.ctx.page.calls, ['about:blank', 'about:blank'])
        self.assertEqual(list(self.c.cfg.session_root.rglob('.artifacts')), [])


if __name__ == '__main__':
    unittest.main()
