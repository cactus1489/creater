"""Synthetic ownership and issuance contracts, never a live browser test."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import subprocess
import sys
import threading
import unittest
from unittest.mock import Mock, patch

import test_online_browser_port as fixtures
from app.flow.online_browser_port import SimulatedBrowserRuntime
from app.flow.online_runner import run_online_prepare
from app.flow.online_approval import UploadEvidence
from app.flow.state_store import StoreBusy
from app.flow.online_execution_barrier import writer_guard


class OwnershipTests(unittest.TestCase):
    def setUp(self):
        self.c=fixtures.OnlineBrowserPortTests()
        self.c.setUp()
        self.addCleanup(self.c.doCleanups)

    def other(self,**changes):
        changes.setdefault('runtime_factory',SimulatedBrowserRuntime)
        port=self.c.make_port(**changes)
        self.addCleanup(port.close)
        return port

    def test_one_session_per_job_and_explicit_retry(self):
        self.assertTrue(self.c.port.start().ok)
        factory=Mock(side_effect=SimulatedBrowserRuntime)
        other=self.other(runtime_factory=factory)
        result=other.start()
        self.assertEqual(result.code,'ONLINE_PORT_SESSION_BUSY')
        self.assertTrue(result.retryable)
        self.assertFalse(result.new_port_required)
        self.assertEqual(result.state,'new')
        factory.assert_not_called()
        self.assertTrue(self.c.port.close().ok)
        self.assertTrue(other.start().ok)
        factory.assert_called_once()

    def test_parallel_distinct_ports_only_one_factory(self):
        entered,release=threading.Event(),threading.Event()
        def factory():
            entered.set()
            if not release.wait(10):raise RuntimeError('test timeout')
            return SimulatedBrowserRuntime()
        one=self.other(runtime_factory=factory)
        two_factory=Mock(side_effect=SimulatedBrowserRuntime)
        two=self.other(runtime_factory=two_factory)
        with ThreadPoolExecutor(1) as pool:
            future=pool.submit(one.start)
            try:
                self.assertTrue(entered.wait(10))
                self.assertEqual(two.start().code,'ONLINE_PORT_SESSION_BUSY')
                two_factory.assert_not_called()
            finally:release.set()
            self.assertTrue(future.result(timeout=10).ok)

    def test_session_lock_is_distinct_from_job_lock(self):
        with self.c.runs.session_lock('job_1'):
            with self.assertRaises(StoreBusy):
                with self.c.runs.session_lock('job_1'):pass
            with self.c.runs.job_lock('job_1'):
                self.assertEqual(self.c.runs.get('job_1').state,'prepared')
            with self.c.runs.session_lock('other_job'):pass

    def test_cross_process_ownership_and_release(self):
        code=('from app.flow.online_run_store import OnlineRunStore; import sys; '
              's=OnlineRunStore(sys.argv[1]); '
              '\nwith s.session_lock("job_1"):\n print("locked",flush=True)\n input()\n')
        child=subprocess.Popen([sys.executable,'-B','-c',code,str(self.c.runs.directory)],
                               stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            with ThreadPoolExecutor(1) as pool:
                self.assertEqual(pool.submit(child.stdout.readline).result(timeout=10).strip(),'locked')
            self.assertEqual(self.c.port.start().code,'ONLINE_PORT_SESSION_BUSY')
            child.communicate('release\n',timeout=10)
            self.assertEqual(child.returncode,0)
            self.assertTrue(self.c.port.start().ok)
        finally:
            if child.poll() is None:child.kill();child.communicate(timeout=10)

    def test_abnormal_process_exit_releases_session(self):
        code=('from app.flow.online_run_store import OnlineRunStore; import sys,os; '
              's=OnlineRunStore(sys.argv[1]); lease=s.session_lock("job_1"); '
              'lease.__enter__(); os._exit(0)')
        child=subprocess.run([sys.executable,'-B','-c',code,str(self.c.runs.directory)],
                             capture_output=True,text=True,timeout=15)
        self.assertEqual(child.returncode,0,child.stderr)
        self.assertTrue(self.c.port.start().ok)

    def test_job_state_cannot_change_inside_factory(self):
        entered,release=threading.Event(),threading.Event()
        def factory():
            entered.set()
            if not release.wait(10):raise RuntimeError('test timeout')
            return SimulatedBrowserRuntime()
        port=self.other(runtime_factory=factory)
        with ThreadPoolExecutor(1) as pool:
            future=pool.submit(port.start)
            try:
                self.assertTrue(entered.wait(10))
                with self.assertRaises(StoreBusy):
                    self.c.runs.transition('job_1','submitted_unknown',expected_record_revision=1)
            finally:release.set()
            self.assertTrue(future.result(timeout=10).ok)
        self.assertEqual(self.c.runs.get('job_1').state,'prepared')

    def test_job_state_cannot_change_during_request(self):
        self.c.activate()
        original=self.c.runtime.request
        def dispatch(*args):
            with self.assertRaises(StoreBusy):
                self.c.runs.transition('job_1','submitted_unknown',expected_record_revision=1)
            return original(*args)
        with writer_guard(self.c.runs.directory,'run'), patch.object(self.c.runtime,'request',side_effect=dispatch):
            self.assertTrue(self.c.port.fill_prompt(fixtures.TEXT).ok)

    def test_revision_change_after_first_gate_blocks_factory(self):
        original=self.c.port._checked
        changed=[]
        def check(request):
            result=original(request)
            if request.actions==('browser',) and not changed:
                changed.append(True)
                self.c.approvals.save(replace(self.c.grant,revision=2),expected_revision=1)
            return result
        with writer_guard(self.c.runs.directory,'run'), patch.object(self.c.port,'_checked',side_effect=check):result=self.c.port.start()
        self.assertEqual(result.code,'ONLINE_REVISION_MISMATCH')
        self.c.factory.assert_not_called()
        with self.c.runs.session_lock('job_1'):pass

    def test_revocation_after_first_gate_blocks_request(self):
        self.c.activate()
        original=self.c.port._checked
        changed=[]
        def check(request):
            result=original(request)
            if request.actions==('prompt',) and not changed:
                changed.append(True)
                self.c.approvals.revoke('approval_1',expected_revision=1)
            return result
        before=len(self.c.runtime.requests)
        with writer_guard(self.c.runs.directory,'run'), patch.object(self.c.port,'_checked',side_effect=check):result=self.c.port.fill_prompt(fixtures.TEXT)
        self.assertEqual(result.code,'ONLINE_APPROVAL_REVOKED')
        self.assertEqual(len(self.c.runtime.requests),before)
        self.assertTrue(result.new_port_required)

    def test_revision_change_inside_factory_never_returns_active(self):
        runtime=SimulatedBrowserRuntime()
        def factory():
            self.c.approvals.save(replace(self.c.grant,revision=2),expected_revision=1)
            return runtime
        port=self.other(runtime_factory=factory)
        with writer_guard(self.c.runs.directory,'run'):
            self.assertEqual(port.start().code,'ONLINE_REVISION_MISMATCH')
        self.assertTrue(runtime.closed)
        self.assertFalse(port.session_active())
        with self.c.runs.session_lock('job_1'):pass

    def test_revocation_during_request_returns_denial_without_claiming_rollback(self):
        self.c.activate()
        original=self.c.runtime.request
        before=len(self.c.runtime.requests)
        def dispatch(*args):
            original(*args)
            self.c.approvals.revoke('approval_1',expected_revision=1)
        with writer_guard(self.c.runs.directory,'run'), patch.object(self.c.runtime,'request',side_effect=dispatch):result=self.c.port.fill_prompt(fixtures.TEXT)
        self.assertEqual(result.code,'ONLINE_APPROVAL_REVOKED')
        self.assertEqual(len(self.c.runtime.requests),before+1)
        self.assertFalse(result.retryable)
        self.assertTrue(self.c.runtime.closed)

    def test_closed_remains_terminal_for_all_bad_inputs(self):
        self.c.activate()
        self.c.port.close()
        for action in (lambda:self.c.port.navigate('wss://bad'),lambda:self.c.port.fill_prompt(''),
                       lambda:self.c.port.upload_references(()),self.c.port.start,self.c.port.login_status):
            result=action()
            self.assertFalse(result.ok)
            self.assertEqual(result.state,'closed')
            self.assertEqual(result.code,'ONLINE_PORT_CLOSED')
            self.assertTrue(result.new_port_required)

    def test_transient_job_busy_retries_same_port(self):
        with writer_guard(self.c.runs.directory,'run'),self.c.runs.job_lock('job_1'):result=self.c.port.start()
        self.assertTrue(result.retryable)
        self.assertFalse(result.new_port_required)
        self.assertEqual(result.state,'new')
        self.assertTrue(self.c.port.start().ok)

    def test_active_busy_preserves_owner_and_can_retry(self):
        self.c.activate()
        before=len(self.c.runtime.requests)
        with writer_guard(self.c.runs.directory,'run'),self.c.runs.job_lock('job_1'):result=self.c.port.login_status()
        self.assertEqual(result.state,'active')
        self.assertTrue(result.retryable)
        self.assertFalse(result.new_port_required)
        self.assertEqual(len(self.c.runtime.requests),before)
        self.assertFalse(self.c.runtime.closed)
        self.assertTrue(self.c.port.login_status().ok)

    def test_fatal_denial_requires_new_port_and_releases_ownership(self):
        self.c.activate()
        self.c.approvals.revoke('approval_1',expected_revision=1)
        result=self.c.port.login_status()
        self.assertTrue(result.new_port_required)
        self.assertFalse(result.retryable)
        self.assertEqual(self.c.port.start().code,'ONLINE_PORT_BLOCKED')
        with self.c.runs.session_lock('job_1'):pass

    def test_close_failure_retains_owner_until_cleanup_succeeds(self):
        self.c.activate()
        other=self.other()
        with patch.object(self.c.runtime,'close',side_effect=RuntimeError('cleanup')):
            result=self.c.port.close()
            self.assertEqual(result.state,'cleanup_failed')
            self.assertTrue(result.retryable)
            self.assertFalse(result.new_port_required)
            self.assertEqual(other.start().code,'ONLINE_PORT_SESSION_BUSY')
        self.assertTrue(self.c.port.close().ok)
        self.assertTrue(other.start().ok)

    def test_factory_failure_releases_owner(self):
        bad=self.other(runtime_factory=Mock(side_effect=RuntimeError('factory')))
        self.assertFalse(bad.start().ok)
        self.assertTrue(bad.start().new_port_required)
        self.assertTrue(self.other().start().ok)

    def test_close_from_other_thread_releases_owner(self):
        self.c.activate()
        with ThreadPoolExecutor(1) as pool:self.assertTrue(pool.submit(self.c.port.close).result(timeout=10).ok)
        self.assertTrue(self.other().start().ok)

    def test_queries_and_prompt_setters_may_repeat(self):
        self.c.activate()
        before=len(self.c.runtime.requests)
        with ThreadPoolExecutor(2) as pool:results=list(pool.map(lambda _:self.c.port.login_status(),range(2)))
        self.assertTrue(all(result.ok for result in results))
        self.assertTrue(self.c.port.fill_prompt(fixtures.TEXT).ok)
        self.assertTrue(self.c.port.fill_prompt(fixtures.TEXT).ok)
        self.assertEqual(len(self.c.runtime.requests),before+4)

    def test_successful_upload_duplicate_is_not_dispatched(self):
        self.c.activate()
        first=self.c.port.upload_references((fixtures.ITEM,))
        before=len(self.c.runtime.requests)
        second=self.c.port.upload_references((fixtures.ITEM,))
        self.assertTrue(first.ok)
        self.assertTrue(second.ok)
        self.assertTrue(second.duplicate)
        self.assertEqual(second.code,'ONLINE_PORT_DUPLICATE_IGNORED')
        self.assertEqual(len(self.c.runtime.requests),before)

    def test_parallel_upload_duplicates_have_one_dispatch(self):
        self.c.activate()
        before=len(self.c.runtime.requests)
        with ThreadPoolExecutor(2) as pool:results=list(pool.map(lambda _:self.c.port.upload_references((fixtures.ITEM,)),range(2)))
        self.assertTrue(all(result.ok for result in results))
        self.assertEqual(sum(result.duplicate for result in results),1)
        self.assertEqual(len(self.c.runtime.requests),before+1)

    def test_duplicate_upload_still_checks_current_approval(self):
        self.c.activate()
        self.assertTrue(self.c.port.upload_references((fixtures.ITEM,)).ok)
        self.c.approvals.revoke('approval_1',expected_revision=1)
        result=self.c.port.upload_references((fixtures.ITEM,))
        self.assertEqual(result.code,'ONLINE_APPROVAL_REVOKED')
        self.assertFalse(result.duplicate)

    def test_upload_unknown_is_not_retryable(self):
        self.c.activate()
        original=self.c.runtime.request
        def uncertain(*args):original(*args);raise RuntimeError('lost ack')
        with patch.object(self.c.runtime,'request',side_effect=uncertain):
            result=self.c.port.upload_references((fixtures.ITEM,))
        self.assertEqual(result.code,'ONLINE_PORT_UPLOAD_OUTCOME_UNKNOWN')
        self.assertFalse(result.retryable)
        before=len(self.c.runtime.requests)
        self.assertFalse(self.c.port.upload_references((fixtures.ITEM,)).ok)
        self.assertEqual(len(self.c.runtime.requests),before)

    def test_partial_upload_overlap_requires_explicit_new_subset(self):
        audio=UploadEvidence('c'*64,20,'audio')
        request=replace(self.c.request,uploads=(fixtures.ITEM,audio))
        prepared=run_online_prepare(store=self.c.approvals,run_store=self.c.runs,job_id='batch_job',
            plan=self.c.plan,request=request,clock=lambda:fixtures.NOW)
        port=self.other(job_id='batch_job',plan_id=prepared.plan_id,request=request)
        self.assertTrue(port.start().ok)
        self.assertTrue(port.navigate('https://example.test').ok)
        self.assertTrue(port.upload_references((fixtures.ITEM,)).ok)
        before=len(port._runtime.requests)
        overlap=port.upload_references((fixtures.ITEM,audio))
        self.assertFalse(overlap.ok)
        self.assertEqual(overlap.code,'ONLINE_PORT_UPLOAD_OVERLAP')
        self.assertEqual(len(port._runtime.requests),before)
        self.assertTrue(port.upload_references((audio,)).ok)
        self.assertTrue(port.upload_references((audio,fixtures.ITEM)).duplicate)

    def test_expiry_after_first_gate_blocks_factory(self):
        times=[fixtures.NOW]
        factory=Mock(side_effect=SimulatedBrowserRuntime)
        port=self.other(clock=lambda:times[0],runtime_factory=factory)
        original=port._checked
        changed=[]
        def check(request):
            result=original(request)
            if request.actions==('browser',) and not changed:
                changed.append(True)
                times[0]=fixtures.NOW.replace(day=10)
            return result
        with patch.object(port,'_checked',side_effect=check):result=port.start()
        self.assertEqual(result.code,'ONLINE_APPROVAL_EXPIRED')
        self.assertTrue(result.new_port_required)
        factory.assert_not_called()

    def test_failed_native_release_does_not_leave_an_owned_handle(self):
        self.c.activate()
        lease=self.c.port._lease
        original=lease.__exit__
        def release(*args):
            original(*args)
            raise OSError('simulated unlock-report failure after handle close')
        with patch.object(lease,'__exit__',side_effect=release):result=self.c.port.close()
        self.assertEqual(result.code,'ONLINE_PORT_CLOSE_FAILED')
        self.assertFalse(self.c.port.session_active())
        self.assertTrue(self.other().start().ok)
        self.assertTrue(self.c.port.close().ok)

    def test_reentrant_close_inside_factory_cannot_drop_ownership(self):
        closes=[]
        def factory():
            closes.append(port.close())
            return SimulatedBrowserRuntime()
        port=self.other(runtime_factory=factory)
        self.assertTrue(port.start().ok)
        self.assertFalse(closes[0].ok)
        self.assertEqual(closes[0].code,'ONLINE_PORT_OPERATION_IN_PROGRESS')
        self.assertEqual(self.other().start().code,'ONLINE_PORT_SESSION_BUSY')

    def test_reentrant_close_inside_request_cannot_drop_ownership(self):
        self.c.activate()
        original=self.c.runtime.request
        closes=[]
        def dispatch(*args):
            closes.append(self.c.port.close())
            original(*args)
        with patch.object(self.c.runtime,'request',side_effect=dispatch):
            self.assertTrue(self.c.port.login_status().ok)
        self.assertFalse(closes[0].ok)
        self.assertEqual(closes[0].code,'ONLINE_PORT_OPERATION_IN_PROGRESS')
        self.assertEqual(self.other().start().code,'ONLINE_PORT_SESSION_BUSY')


if __name__=='__main__':unittest.main()
