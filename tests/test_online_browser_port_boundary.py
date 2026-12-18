"""Real store/barrier races with metadata or injected local drivers only."""
from dataclasses import replace
import threading
import unittest
from unittest.mock import patch

import test_online_browser_port as fixtures
from test_online_execution_barrier import make_test_domain
from app.flow.online_approval_store import OnlineApprovalStore
from app.flow.online_run_store import OnlineRunStore
from app.flow.online_browser_port import OnlineBrowserPort
from app.flow.online_execution_barrier import OnlineExecutionBarrier
from app.flow.state_store import StoreBusy, file_lock


class BrowserBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.c = fixtures.OnlineBrowserPortTests()
        self.c.setUp()
        self.addCleanup(self.c.doCleanups)
        self.barrier = OnlineExecutionBarrier(self.c.root)

    def args(self, **changes):
        args = dict(barrier=self.barrier, approval_store=self.c.approvals,
            run_store=self.c.runs, job_id='job_1', plan_id=self.c.prepared.plan_id,
            plan=self.c.plan, request=self.c.request, clock=lambda: fixtures.NOW,
            runtime_factory=self.c.factory)
        args.update(changes)
        return args

    def peer_domain(self):
        root = self.c.root / 'peer'
        root.mkdir()
        barrier = make_test_domain(root)
        return barrier, OnlineApprovalStore(root/'domain_approval'), OnlineRunStore(root/'domain_run')

    def assert_released(self):
        with self.c.runs.session_lock('job_1'):
            pass
        outcomes = []
        def enter():
            try:
                with self.barrier.hold(): outcomes.append('entered')
            except Exception as error: outcomes.append(type(error).__name__)
        thread = threading.Thread(target=enter)
        thread.start(); thread.join(8)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcomes, ['entered'])

    def race(self, invoke, owner, method, select):
        """Pause AFTER the real final check; a separate writer must see Busy."""
        entered, release = threading.Event(), threading.Event()
        outcomes = []
        original = getattr(owner, method)
        def revoke():
            if not entered.wait(8):
                outcomes.append('gate_timeout'); release.set(); return
            try:
                self.c.approvals.revoke('approval_1', expected_revision=1)
                outcomes.append('revoked')
            except StoreBusy:
                outcomes.append('busy')
            except Exception as error:
                outcomes.append(type(error).__name__)
            finally:
                release.set()
        def gated(*args, **kwargs):
            value = original(*args, **kwargs)
            if select(args, kwargs):
                entered.set()
                if not release.wait(8): raise RuntimeError('bounded gate timeout')
            return value
        thread = threading.Thread(target=revoke)
        thread.start()
        try:
            with patch.object(owner, method, side_effect=gated): result = invoke()
        finally:
            release.set(); thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertTrue(entered.is_set())
        self.assertEqual(outcomes, ['busy'])
        self.assertTrue(result.ok, result.code)
        self.assertFalse(self.c.approvals.load('approval_1').revoked)
        self.assertTrue(self.c.port.close().ok)
        revoked = self.c.approvals.revoke('approval_1', expected_revision=1)
        self.assertTrue(revoked.revoked)
        self.assert_released()
        return result

    @staticmethod
    def final_check(action):
        count = 0
        def select(args, kwargs):
            nonlocal count
            if args[0].actions == (action,): count += 1
            return args[0].actions == (action,) and count == 2
        return select

    def test_missing_explicit_barrier_rejected_at_construction(self):
        args = self.args(); args.pop('barrier')
        with self.assertRaises(ValueError): OnlineBrowserPort(**args)
        self.c.factory.assert_not_called()

    def test_none_barrier_rejected_at_construction(self):
        with self.assertRaises(ValueError): OnlineBrowserPort(**self.args(barrier=None))
        self.c.factory.assert_not_called()

    def test_approval_domain_mismatch_rejected(self):
        _, approvals, _ = self.peer_domain()
        with self.assertRaises(ValueError): OnlineBrowserPort(**self.args(approval_store=approvals))
        self.c.factory.assert_not_called()

    def test_run_domain_mismatch_rejected(self):
        _, _, runs = self.peer_domain()
        with self.assertRaises(ValueError): OnlineBrowserPort(**self.args(run_store=runs))
        self.c.factory.assert_not_called()

    def test_explicit_barrier_domain_mismatch_rejected(self):
        barrier, _, _ = self.peer_domain()
        with self.assertRaises(ValueError): OnlineBrowserPort(**self.args(barrier=barrier))
        self.c.factory.assert_not_called()

    def test_missing_binding_rejected_at_construction(self):
        original = self.barrier.manifest_path
        saved = original.with_suffix('.saved')
        original.rename(saved)
        try:
            with self.assertRaises(ValueError): OnlineBrowserPort(**self.args())
        finally: saved.rename(original)
        self.c.factory.assert_not_called()

    def test_binding_removed_after_construction_blocks_factory(self):
        original = self.barrier.manifest_path
        saved = original.with_suffix('.saved')
        original.rename(saved)
        try:
            result = self.c.port.start()
            self.assertFalse(result.ok)
            self.c.factory.assert_not_called()
        finally: saved.rename(original)
        self.assert_released()

    def test_final_factory_gate_excludes_concurrent_revoke(self):
        result = self.race(self.c.port.start, self.c.port, '_checked', self.final_check('browser'))
        self.c.factory.assert_called_once_with()
        self.assertTrue(result.simulated_only)
        self.assertFalse(result.executed)

    def test_final_request_gate_excludes_concurrent_revoke(self):
        self.c.activate()
        before = len(self.c.runtime.requests)
        self.race(lambda:self.c.port.fill_prompt(fixtures.TEXT), self.c.port,
                  '_checked', self.final_check('prompt'))
        self.assertEqual(len(self.c.runtime.requests), before+1)

    def test_runtime_request_itself_excludes_concurrent_revoke(self):
        self.c.activate()
        self.race(lambda:self.c.port.fill_prompt(fixtures.TEXT), self.c.runtime,
                  'request', lambda args, kwargs:True)

    def test_success_result_processing_still_owns_barrier(self):
        self.race(self.c.port.start, self.c.port, '_result',
                  lambda args, kwargs:args[1] == 'ONLINE_PORT_SIMULATED_READY')

    def test_revoke_completed_first_never_calls_factory(self):
        self.c.approvals.revoke('approval_1', expected_revision=1)
        self.assertEqual(self.c.port.start().code, 'ONLINE_APPROVAL_REVOKED')
        self.c.factory.assert_not_called()
        self.assert_released()

    def test_revision_change_completed_first_never_calls_factory(self):
        self.c.approvals.save(replace(self.c.grant, revision=2), expected_revision=1)
        self.assertEqual(self.c.port.start().code, 'ONLINE_REVISION_MISMATCH')
        self.c.factory.assert_not_called()
        self.assert_released()

    def test_controller_unknown_state_is_not_a_browser_permission(self):
        self.c.runs.transition('job_1', 'submitted_unknown', expected_record_revision=1)
        self.assertEqual(self.c.port.start().code, 'ONLINE_PORT_RECORD_MISMATCH')
        self.c.factory.assert_not_called()
        self.assert_released()

    def test_barrier_busy_refuses_factory_and_can_retry(self):
        entered, release = threading.Event(), threading.Event()
        def owner():
            with self.barrier.hold():
                entered.set(); release.wait(8)
        thread = threading.Thread(target=owner); thread.start()
        try:
            self.assertTrue(entered.wait(8))
            result = self.c.port.start()
            self.assertFalse(result.ok)
            self.assertTrue(result.retryable)
            self.c.factory.assert_not_called()
        finally: release.set(); thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertTrue(self.c.port.start().ok)
        self.c.port.close(); self.assert_released()

    def test_barrier_access_failure_refuses_factory(self):
        with patch('app.flow.online_execution_barrier._open_lock', side_effect=PermissionError('private path')):
            result = self.c.port.start()
        self.assertFalse(result.ok)
        self.assertNotIn('private', repr(result))
        self.c.factory.assert_not_called()
        self.assert_released()

    def test_exception_before_runtime_releases_all_short_locks(self):
        with patch.object(self.c.port, '_checked', side_effect=RuntimeError('private data')):
            result = self.c.port.start()
        self.assertFalse(result.ok)
        self.c.factory.assert_not_called()
        self.assertNotIn('private', repr(result))
        self.assert_released()

    def test_exception_in_runtime_releases_session_and_barrier(self):
        self.c.activate()
        with patch.object(self.c.runtime, 'request', side_effect=RuntimeError('private data')):
            result = self.c.port.fill_prompt(fixtures.TEXT)
        self.assertFalse(result.ok)
        self.assertFalse(result.retryable)
        self.assertTrue(self.c.runtime.closed)
        self.assert_released()

    def test_same_thread_outer_barrier_reentry(self):
        with self.barrier.hold():
            self.assertTrue(self.c.port.start().ok)
            self.assertTrue(self.c.port.navigate('https://example.test/fixture').ok)
        self.c.port.close(); self.assert_released()

    def test_inner_job_lock_cannot_invert_authority_barrier(self):
        with self.c.runs.job_lock('job_1'):
            result = self.c.port.start()
        self.assertEqual(result.code, 'ONLINE_PORT_LOCK_ORDER')
        self.assertFalse(result.retryable)
        self.c.factory.assert_not_called()
        self.assert_released()

    def test_live_port_revalidates_mutated_store_paths(self):
        original = self.c.approvals.directory
        _, approvals, _ = self.peer_domain()
        self.c.approvals.directory = approvals.directory
        try:
            self.assertFalse(self.c.port.start().ok)
            self.c.factory.assert_not_called()
        finally: self.c.approvals.directory = original
        self.assert_released()


class LocalRuntimeBoundaryTests(unittest.TestCase):
    def setUp(self):
        import test_playwright_runtime as local
        self.local = local.PortRuntimeTests()
        self.local.setUp()
        self.addCleanup(self.local.doCleanups)
        self.c = self.local.c
        self.c.port = self.local.port
        self.barrier = self.c.barrier

    def assert_released(self):
        BrowserBoundaryTests.assert_released(self)
        with file_lock(self.local.cfg.lock_path, root=self.local.cfg.session_root): pass

    def test_final_local_driver_gate_excludes_concurrent_revoke(self):
        count = 0
        def select(args, kwargs):
            nonlocal count
            if args[0].actions == ('browser',): count += 1
            return args[0].actions == ('browser',) and count == 3
        result = BrowserBoundaryTests.race(self, self.c.port.start, self.c.port, '_checked', select)
        self.assertEqual(result.code, 'ONLINE_PORT_LOCAL_READY')
        self.local.driver.chromium.launch_persistent_context.assert_called_once()

    def test_final_capture_gate_excludes_concurrent_revoke(self):
        self.assertTrue(self.c.port.start().ok)
        result = BrowserBoundaryTests.race(self, self.c.port.check_local_fixture, self.c.port,
            '_checked', BrowserBoundaryTests.final_check('browser'))
        self.assertIsNotNone(result.local_evidence)

    def test_capture_result_processing_still_owns_barrier(self):
        self.assertTrue(self.c.port.start().ok)
        result = BrowserBoundaryTests.race(self, self.c.port.check_local_fixture, self.c.port,
            '_result', lambda args, kwargs:args[1] == 'ONLINE_PORT_LOCAL_FIXTURE_OK')
        self.assertIsNotNone(result.local_evidence)


if __name__ == '__main__': unittest.main()
