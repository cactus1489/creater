"""Synthetic local coordination, never generation permission or remote dispatch."""
from dataclasses import asdict, replace
from datetime import datetime, timezone
import importlib
import multiprocessing
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.flow.cost_ledger import CostLedger
from app.flow.online_approval import OnlineApproval
from app.flow.online_approval_store import OnlineApprovalStore
from app.flow.online_preflight import PreflightRequest
from app.flow.online_runner import OnlinePlan, run_online_prepare
from app.flow.online_run_store import OnlineRunStore


NOW = datetime(2026, 12, 11, tzinfo=timezone.utc)


def _child_coordinate(root, phase, before, queue=None, start=None):
    """Kill only this test child at a persisted journal boundary."""
    from app.flow.online_cost_coordinator import OnlineCostCoordinator, CostBinding
    root = Path(root)
    runs, approvals = OnlineRunStore(root/'runs'), OnlineApprovalStore(root/'approvals')
    ledger = CostLedger(root/'ledger', currency='TEST_CREDIT', total_limit='10', clock=lambda:NOW)
    plan = OnlinePlan('local_test','project','a'*64,'session',('browser',))
    request = PreflightRequest('approval',1,'local_test','project','a'*64,'session',('browser',))
    prepared = run_online_prepare(store=approvals,plan=plan,request=request,clock=lambda:NOW)
    binding = CostBinding('job','logical_job',prepared.plan_id,plan,request,'TEST_CREDIT','6','6')
    coordinator = OnlineCostCoordinator(root/'coordinator',run_store=runs,ledger=ledger,
        approval_store=approvals,clock=lambda:NOW)
    if start is not None:
        queue.put(('ready','',False))
        start.wait(30)
    original = coordinator._save
    def interrupted(document):
        event_phase = document['events'][-1]['record']['phase'] if document['events'] else ''
        if phase and event_phase == phase and before: os._exit(71)
        original(document)
        if phase and event_phase == phase and not before: os._exit(72)
    with patch.object(coordinator,'_save',side_effect=interrupted):
        result = coordinator.coordinate(binding)
        if phase in ('settlement_pending','settled'):
            result = coordinator.settle_local(binding,actual_cost='4',evidence_id='receipt')
    if queue is not None: queue.put((result.status,result.code,result.executed))


def child_coordinate(root, phase, before, queue=None, start=None):
    from app.flow.cost_ledger import LedgerBusy
    from app.flow.online_cost_coordinator import CoordinationBusy
    from app.flow.state_store import StoreBusy
    try:
        _child_coordinate(root,phase,before,queue,start)
    except (LedgerBusy,CoordinationBusy,StoreBusy):
        if queue is None: raise
        queue.put(('blocked','ONLINE_COST_BUSY',False))


class CoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.mod = importlib.import_module('app.flow.online_cost_coordinator')
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        for name in ('approvals','runs','ledger','coordinator'): (self.root/name).mkdir()
        from test_online_execution_barrier import make_test_domain
        make_test_domain(self.root,approval=self.root/'approvals',run=self.root/'runs',
                         ledger=self.root/'ledger',coordinator=self.root/'coordinator')
        self.approvals = OnlineApprovalStore(self.root/'approvals')
        self.approval = OnlineApproval('approval','local_test','project','a'*64,'session',1,
            '2026-12-01T00:00:00+00:00','2027-01-01T00:00:00+00:00',browser=True,generation=True,
            network=True,login=True,prompt=True,origins=('https://example.test',),prompt_sha256='b'*64)
        self.approvals.save(self.approval,expected_revision=0)
        self.runs = OnlineRunStore(self.root/'runs')
        self.ledger = CostLedger(self.root/'ledger',currency='TEST_CREDIT',total_limit='10',create=True,clock=lambda:NOW)
        self.plan = OnlinePlan('local_test','project','a'*64,'session',('browser',))
        self.request = PreflightRequest('approval',1,'local_test','project','a'*64,'session',('browser',))
        self.prepared = run_online_prepare(store=self.approvals,run_store=self.runs,job_id='job',
            plan=self.plan,request=self.request,clock=lambda:NOW)
        self.binding = self.mod.CostBinding('job','logical_job',self.prepared.plan_id,
            self.plan,self.request,'TEST_CREDIT','6','6')
        self.coordinator = self.make(create=True)

    def make(self, **kwargs):
        return self.mod.OnlineCostCoordinator(self.root/'coordinator',run_store=self.runs,
            ledger=self.ledger,approval_store=self.approvals,clock=lambda:NOW,**kwargs)

    def test_normal_local_intent_binds_all_revisions_without_submission_permission(self):
        result = self.coordinator.coordinate(self.binding)
        self.assertEqual(result.status,'intent_recorded')
        self.assertFalse(result.executed)
        self.assertFalse(result.submission_allowed)
        self.assertTrue(result.simulated_only)
        record = self.coordinator.get('job')
        self.assertEqual(record.binding,self.binding)
        self.assertEqual((record.cost_revision,record.run_revision),(2,2))
        self.assertEqual(self.ledger.get('job').state,'submission_unknown')
        self.assertEqual(self.runs.get('job').state,'submitted_unknown')
        self.assertEqual(self.ledger.balance().reserved,'6')

    def test_duplicate_does_not_repeat_ledger_operations_or_change_journal(self):
        self.coordinator.coordinate(self.binding)
        before = self.coordinator.path.read_bytes()
        with patch.object(self.ledger,'reserve',side_effect=AssertionError('duplicate reserve')), \
             patch.object(self.ledger,'mark_submitted',side_effect=AssertionError('duplicate intent')):
            result = self.coordinator.coordinate(self.binding)
        self.assertEqual(result.code,'ONLINE_COST_DUPLICATE_BLOCKED')
        self.assertTrue(result.duplicate)
        self.assertEqual(before,self.coordinator.path.read_bytes())

    def test_same_logical_job_with_different_online_job_is_blocked(self):
        self.coordinator.coordinate(self.binding)
        result = self.coordinator.coordinate(replace(self.binding,job_id='different_job'))
        self.assertEqual(result.code,'ONLINE_COST_BINDING_CONFLICT')
        self.assertEqual(self.ledger.balance().reserved,'6')

    def test_same_job_with_different_logical_id_or_budget_is_blocked(self):
        self.coordinator.coordinate(self.binding)
        for changed in (replace(self.binding,logical_operation_id='other'),replace(self.binding,amount='5')):
            self.assertEqual(self.coordinator.coordinate(changed).code,'ONLINE_COST_BINDING_CONFLICT')

    def test_preexisting_reserved_settled_released_or_unknown_is_not_owned(self):
        self.ledger.reserve('job',amount='6',max_cost='6',reason='unrelated_reservation')
        result = self.coordinator.coordinate(self.binding)
        self.assertEqual(result.status,'manual_review_required')
        self.assertEqual(len(self.ledger.history('job')),1)

    def test_released_record_does_not_count_as_new_reservation(self):
        self.ledger.reserve('job',amount='6',max_cost='6',reason='unrelated')
        self.ledger.release('job',expected_revision=1,reason='cancelled')
        result = self.coordinator.coordinate(self.binding)
        self.assertEqual(result.status,'manual_review_required')
        self.assertEqual(self.ledger.get('job').state,'released')
        self.assertEqual(self.runs.get('job').state,'prepared')

    def test_settled_record_does_not_count_as_new_reservation(self):
        self.ledger.reserve('job',amount='6',max_cost='6',reason='unrelated')
        self.ledger.mark_submitted('job',expected_revision=1,reason='old_intent')
        self.ledger.settle('job',actual_cost='3',evidence_id='old_receipt',expected_revision=2,reason='charged')
        result = self.coordinator.coordinate(self.binding)
        self.assertEqual(result.status,'manual_review_required')
        self.assertEqual(self.ledger.balance().spent,'3')

    def test_approval_revision_mismatch_creates_no_cost_reservation(self):
        self.approvals.save(replace(self.approval,revision=2),expected_revision=1)
        result = self.coordinator.coordinate(self.binding)
        self.assertEqual(result.code,'ONLINE_REVISION_MISMATCH')
        self.assertEqual(self.ledger.balance().reserved,'0')

    def test_generation_request_remains_denied_before_reservation(self):
        changed = replace(self.binding,plan=replace(self.plan,actions=('generation',)),
            request=replace(self.request,actions=('generation',),origins=('https://example.test',),prompt_sha256='b'*64))
        result = self.coordinator.coordinate(changed)
        self.assertEqual(result.code,'ONLINE_COST_CONTROL_REQUIRED')
        self.assertEqual(self.ledger.balance().reserved,'0')

    def test_cost_limit_exceeded_never_marks_submission(self):
        result = self.coordinator.coordinate(replace(self.binding,amount='11',max_cost='11'))
        self.assertEqual(result.code,'ONLINE_COST_LIMIT_EXCEEDED')
        self.assertEqual(self.runs.get('job').state,'prepared')
        self.assertEqual(self.ledger.balance().reserved,'0')

    def test_corrupt_store_and_run_mismatch_fail_closed(self):
        self.runs.transition('job','failed',expected_record_revision=1)
        result = self.coordinator.coordinate(self.binding)
        self.assertEqual(result.status,'manual_review_required')
        self.assertTrue(result.manual_review_persisted)
        self.assertEqual(self.runs.get('job').state,'failed')
        self.assertEqual(self.ledger.balance().reserved,'0')

    def test_unknown_cost_is_held_and_never_automatically_released(self):
        self.coordinator.coordinate(self.binding)
        self.ledger.mark_uncertain('job',expected_revision=2,reason='charge_unknown')
        with patch.object(self.ledger,'release',side_effect=AssertionError('refund')):
            result = self.make().recover(self.binding)
        self.assertEqual(result.status,'manual_review_required')
        self.assertEqual(result.record.cost_revision,3)
        self.assertEqual(self.ledger.balance().reserved,'6')

    def test_local_settlement_is_idempotent_and_keeps_run_state_separate(self):
        self.coordinator.coordinate(self.binding)
        result = self.coordinator.settle_local(self.binding,actual_cost='4',evidence_id='test_receipt')
        self.assertEqual(result.status,'settled')
        snapshots = (self.coordinator.path.read_bytes(),self.ledger.path.read_bytes(),self.runs.path.read_bytes())
        result = self.make().settle_local(self.binding,actual_cost='4',evidence_id='test_receipt')
        self.assertTrue(result.duplicate)
        self.assertEqual(snapshots,(self.coordinator.path.read_bytes(),self.ledger.path.read_bytes(),self.runs.path.read_bytes()))
        self.assertEqual(self.runs.get('job').state,'submitted_unknown')
        self.assertEqual(self.ledger.balance().spent,'4')
        conflict = self.coordinator.settle_local(self.binding,actual_cost='5',evidence_id='test_receipt')
        self.assertEqual(conflict.code,'ONLINE_COST_SETTLEMENT_CONFLICT')

    def test_settlement_after_uncertain_cost_preserves_evidence_binding(self):
        self.coordinator.coordinate(self.binding)
        self.ledger.mark_uncertain('job',expected_revision=2,reason='charge_unknown')
        self.coordinator.recover(self.binding)
        result = self.coordinator.settle_local(self.binding,actual_cost='0',evidence_id='confirmed_no_charge')
        self.assertEqual(result.status,'settled')
        self.assertEqual(self.ledger.balance().available,'10')

    def test_saving_before_and_after_each_boundary_can_recover_without_dispatch(self):
        # Independent stores per boundary; only synthetic local ledger mutation.
        phases = ('bound','reservation_pending','reserved','ledger_intent_pending',
                  'ledger_intent_recorded','run_intent_pending','intent_recorded')
        for phase in phases:
            for before in (True,False):
                with self.subTest(phase=phase,before=before):
                    self._reset_case()
                    original = self.coordinator._save
                    def interrupted(document):
                        hit = document['events'] and document['events'][-1]['record']['phase'] == phase
                        if hit and before: raise OSError('injected private path')
                        original(document)
                        if hit and not before: raise OSError('lost acknowledgement')
                    with patch.object(self.coordinator,'_save',side_effect=interrupted):
                        result = self.coordinator.coordinate(self.binding)
                    self.assertFalse(result.executed)
                    fresh = self.make()
                    if phase == 'bound' and before:
                        restored = fresh.coordinate(self.binding)
                    else:
                        restored = fresh.recover(self.binding)
                    self.assertEqual(restored.status,'intent_recorded')
                    self.assertEqual(len(self.ledger.history('job')),2)
                    self.assertEqual(self.runs.get('job').revision,2)
                    self.assertFalse(restored.submission_allowed)

    def test_store_mutation_before_and_after_commit_is_recovered_from_pending_marker(self):
        for store_name,method in (('ledger','reserve'),('ledger','mark_submitted'),('runs','transition')):
            for before in (True,False):
                with self.subTest(method=method,before=before):
                    self._reset_case()
                    store = getattr(self,store_name)
                    original = getattr(store,method)
                    def interrupted(*args,**kwargs):
                        if before: raise OSError('before commit')
                        original(*args,**kwargs)
                        raise OSError('commit acknowledgement lost')
                    with patch.object(store,method,side_effect=interrupted):
                        result = self.coordinator.coordinate(self.binding)
                    self.assertEqual(result.status,'recovery_required')
                    self.assertEqual(self.make().recover(self.binding).status,'intent_recorded')
                    self.assertEqual(len(self.ledger.history('job')),2)
                    self.assertEqual(self.runs.get('job').revision,2)

    def test_pending_record_needs_explicit_recovery_not_ordinary_duplicate_call(self):
        original = self.coordinator._save
        def interrupted(document):
            original(document)
            if document['events'][-1]['record']['phase'] == 'reservation_pending': raise OSError('pause')
        with patch.object(self.coordinator,'_save',side_effect=interrupted):
            self.coordinator.coordinate(self.binding)
        with patch.object(self.ledger,'reserve',side_effect=AssertionError('implicit retry')):
            self.assertEqual(self.coordinator.coordinate(self.binding).code,'ONLINE_COST_RECOVERY_REQUIRED')
        self.assertEqual(self.make().recover(self.binding).status,'intent_recorded')

    def test_settlement_journal_errors_before_and_after_commit_are_idempotent(self):
        for phase in ('settlement_pending','settled'):
            for before in (True,False):
                with self.subTest(phase=phase,before=before):
                    self._reset_case()
                    self.coordinator.coordinate(self.binding)
                    original = self.coordinator._save
                    def interrupted(document):
                        hit = document['events'][-1]['record']['phase'] == phase
                        if hit and before: raise OSError('before commit')
                        original(document)
                        if hit and not before: raise OSError('lost acknowledgement')
                    with patch.object(self.coordinator,'_save',side_effect=interrupted):
                        result = self.coordinator.settle_local(self.binding,actual_cost='4',evidence_id='receipt')
                    self.assertFalse(result.executed)
                    final = self.make().settle_local(self.binding,actual_cost='4',evidence_id='receipt')
                    self.assertEqual(final.status,'settled')
                    self.assertEqual(len(self.ledger.history('job')),3)

    def test_revocation_after_reservation_blocks_next_checkpoint_and_preserves_budget(self):
        original = self.ledger.reserve
        def revoke_after_reservation(*args,**kwargs):
            cost = original(*args,**kwargs)
            self.approvals.revoke('approval',expected_revision=1)
            return cost
        with patch.object(self.ledger,'reserve',side_effect=revoke_after_reservation):
            result = self.coordinator.coordinate(self.binding)
        self.assertEqual(result.status,'manual_review_required')
        self.assertEqual(result.code,'ONLINE_APPROVAL_REVOKED')
        self.assertEqual(self.ledger.get('job').state,'reserved')
        self.assertEqual(self.ledger.balance().reserved,'6')
        self.assertEqual(self.runs.get('job').state,'prepared')

    def test_local_settlement_cleanup_can_finish_after_revocation(self):
        self.coordinator.coordinate(self.binding)
        self.approvals.revoke('approval',expected_revision=1)
        result = self.coordinator.settle_local(self.binding,actual_cost='4',evidence_id='receipt')
        self.assertEqual(result.status,'settled')
        self.assertFalse(result.submission_allowed)

    def test_mismatching_ledger_readback_is_not_accepted(self):
        original = self.ledger.reserve
        def wrong_readback(*args,**kwargs):
            record = original(*args,**kwargs)
            return replace(record,reason='wrong_receipt')
        with patch.object(self.ledger,'reserve',side_effect=wrong_readback):
            result = self.coordinator.coordinate(self.binding)
        self.assertEqual(result.status,'manual_review_required')
        self.assertEqual(self.ledger.balance().reserved,'6')
        self.assertEqual(self.runs.get('job').state,'prepared')

    def test_run_advanced_outside_coordinator_is_manual_review_not_rollback(self):
        self.coordinator.coordinate(self.binding)
        self.runs.transition('job','submitted_confirmed',expected_record_revision=2)
        result = self.make().recover(self.binding)
        self.assertEqual(result.status,'manual_review_required')
        self.assertEqual(self.runs.get('job').state,'submitted_confirmed')
        self.assertEqual(self.ledger.balance().reserved,'6')

    def test_corrupt_journal_is_denied_without_raw_error_or_budget_reset(self):
        self.coordinator.coordinate(self.binding)
        self.coordinator.path.write_bytes(b'{corrupt private path')
        result = self.coordinator.recover(self.binding)
        self.assertEqual(result.status,'manual_review_required')
        self.assertFalse(result.manual_review_persisted)
        self.assertFalse(result.executed)
        self.assertNotIn('private',result.code)
        self.assertEqual(self.ledger.balance().reserved,'6')

    def test_coordinator_path_and_store_scope_are_explicit(self):
        with self.assertRaises(self.mod.CoordinationError):
            self.mod.OnlineCostCoordinator(Path('relative'),run_store=self.runs,ledger=self.ledger,approval_store=self.approvals)
        with self.assertRaises(self.mod.CoordinationError):
            self.mod.OnlineCostCoordinator(self.root/'runs',run_store=self.runs,ledger=self.ledger,approval_store=self.approvals)
        import os
        alias = self.root/'journal_alias.json'
        os.link(self.coordinator.path,alias)
        self.assertFalse(self.coordinator.coordinate(self.binding).executed)
        self.assertEqual(self.ledger.balance().reserved,'0')

    def test_real_process_crash_at_settlement_boundaries_keeps_one_charge(self):
        context = multiprocessing.get_context('spawn')
        for phase in ('settlement_pending','settled'):
            with self.subTest(phase=phase):
                self._reset_case(); self.coordinator.coordinate(self.binding)
                process = context.Process(target=child_coordinate,args=(str(self.root),phase,False))
                process.start(); process.join(20)
                if process.is_alive(): process.terminate(); process.join(5)
                self.assertEqual(process.exitcode,72)
                result = self.make().settle_local(self.binding,actual_cost='4',evidence_id='receipt')
                self.assertEqual(result.status,'settled')
                self.assertEqual(len(self.ledger.history('job')),3)

    def test_internal_ledger_save_errors_keep_pending_recoverable(self):
        for state in ('reserved','submission_unknown','settled'):
            for before in (True,False):
                with self.subTest(state=state,before=before):
                    self._reset_case()
                    if state == 'settled': self.coordinator.coordinate(self.binding)
                    original = self.ledger._write
                    def interrupted(document):
                        hit = document['events'][-1]['record']['state'] == state
                        if hit and before: raise OSError('internal before commit')
                        original(document)
                        if hit and not before: raise OSError('internal acknowledgement lost')
                    with patch.object(self.ledger,'_write',side_effect=interrupted):
                        result = (self.coordinator.settle_local(self.binding,actual_cost='4',evidence_id='receipt')
                            if state == 'settled' else self.coordinator.coordinate(self.binding))
                    self.assertEqual(result.status,'recovery_required')
                    fresh = self.make()
                    restored = (fresh.settle_local(self.binding,actual_cost='4',evidence_id='receipt')
                        if state == 'settled' else fresh.recover(self.binding))
                    self.assertEqual(restored.status,'settled' if state == 'settled' else 'intent_recorded')
                    self.assertEqual(len(self.ledger.history('job')),3 if state == 'settled' else 2)

    def test_internal_run_save_errors_keep_pending_recoverable(self):
        for before in (True,False):
            with self.subTest(before=before):
                self._reset_case()
                original = self.runs._write
                def interrupted(document):
                    if before: raise OSError('internal before commit')
                    original(document)
                    raise OSError('internal acknowledgement lost')
                with patch.object(self.runs,'_write',side_effect=interrupted):
                    result = self.coordinator.coordinate(self.binding)
                self.assertEqual(result.status,'recovery_required')
                self.assertEqual(self.make().recover(self.binding).status,'intent_recorded')
                self.assertEqual(self.runs.get('job').revision,2)

    def test_settled_record_still_checks_for_store_mismatch(self):
        for method in ('coordinate','recover','settle_local'):
            with self.subTest(method=method):
                self._reset_case()
                self.coordinator.coordinate(self.binding)
                self.coordinator.settle_local(self.binding,actual_cost='4',evidence_id='receipt')
                self.runs.transition('job','submitted_confirmed',expected_record_revision=2)
                if method == 'settle_local':
                    result = self.coordinator.settle_local(self.binding,actual_cost='4',evidence_id='receipt')
                else: result = getattr(self.coordinator,method)(self.binding)
                self.assertEqual(result.status,'manual_review_required')
                self.assertTrue(result.manual_review_persisted)
                self.assertEqual(self.coordinator.get('job').phase,'manual_review_required')
                self.assertEqual(self.ledger.balance().spent,'4')
                self.assertEqual(self.runs.get('job').state,'submitted_confirmed')

    def _reset_case(self):
        # Rebind this fixture to a new, empty temp directory; never delete data.
        self.setUp()

    def test_settlement_commit_then_error_recovers_without_double_charge(self):
        self.coordinator.coordinate(self.binding)
        original = self.ledger.settle
        def committed(*args,**kwargs):
            original(*args,**kwargs)
            raise OSError('lost acknowledgement')
        with patch.object(self.ledger,'settle',side_effect=committed):
            result = self.coordinator.settle_local(self.binding,actual_cost='4',evidence_id='receipt')
        self.assertFalse(result.executed)
        result = self.make().settle_local(self.binding,actual_cost='4',evidence_id='receipt')
        self.assertEqual(result.status,'settled')
        self.assertEqual(len(self.ledger.history('job')),3)

    def test_separate_coordination_lock_releases_after_failure_and_never_nests_job_lock(self):
        with self.mod.file_lock(self.coordinator.lock_path,root=self.coordinator.directory):
            result = self.coordinator.coordinate(self.binding)
        self.assertEqual(result.code,'ONLINE_COST_BUSY')
        self.assertEqual(self.coordinator.coordinate(self.binding).status,'intent_recorded')

    def test_real_process_crash_at_each_saved_stage_releases_lock_and_recovers(self):
        context = multiprocessing.get_context('spawn')
        for phase in ('bound','reservation_pending','reserved','ledger_intent_pending',
                      'ledger_intent_recorded','run_intent_pending','intent_recorded'):
            with self.subTest(phase=phase):
                self._reset_case()
                process = context.Process(target=child_coordinate,args=(str(self.root),phase,False))
                process.start(); process.join(20)
                if process.is_alive(): process.terminate(); process.join(5)
                self.assertEqual(process.exitcode,72)
                result = self.make().recover(self.binding)
                self.assertEqual(result.status,'intent_recorded')
                self.assertEqual(len(self.ledger.history('job')),2)
                self.assertFalse(result.executed)

    def test_concurrent_processes_share_one_intent(self):
        context = multiprocessing.get_context('spawn')
        queue, start = context.Queue(), context.Event(); self.addCleanup(queue.close)
        processes = [context.Process(target=child_coordinate,args=(str(self.root),'',False,queue,start)) for _ in range(3)]
        try:
            for process in processes:
                process.start()
                self.assertEqual(queue.get(timeout=15)[0],'ready')
            start.set()
            for process in processes: process.join(20)
            self.assertTrue(all(process.exitcode == 0 for process in processes))
            results = [queue.get(timeout=3) for _ in processes]
            self.assertEqual(sum(status == 'intent_recorded' for status,_,_ in results),1)
            self.assertTrue(all(not executed for _,_,executed in results))
            self.assertEqual(len(self.ledger.history('job')),2)
        finally:
            for process in processes:
                if process.is_alive(): process.terminate(); process.join(5)

    def test_actual_submission_is_always_blocked_even_with_mock_submitter(self):
        import socket, subprocess
        with patch.object(socket,'socket',side_effect=AssertionError('network')), \
             patch.object(subprocess,'Popen',side_effect=AssertionError('browser')), \
             patch('app.flow.online_browser_port.SimulatedBrowserRuntime.request',side_effect=AssertionError('dispatch')) as submitter, \
             patch('app.flow.playwright_runtime.LocalPlaywrightRuntime.start',side_effect=AssertionError('runtime')) as runtime:
            self.coordinator.coordinate(self.binding)
            result = self.coordinator.submit()
        submitter.assert_not_called()
        runtime.assert_not_called()
        self.assertEqual(result.code,'ONLINE_COST_EXTERNAL_SUBMISSION_DISABLED')
        self.assertFalse(result.executed)
        self.assertFalse(result.submission_allowed)


if __name__ == '__main__':
    unittest.main()
