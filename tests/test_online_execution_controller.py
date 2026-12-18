"""Internal-only orchestration with real isolated stores and native barriers."""
from dataclasses import asdict, replace
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import multiprocessing
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from test_online_execution_barrier import make_test_domain
from app.flow.online_approval import OnlineApproval, canonical
from app.flow.online_approval_store import OnlineApprovalStore
from app.flow.online_runner import OnlinePlan, run_online_prepare
from app.flow.online_preflight import PreflightRequest
from app.flow.online_run_store import OnlineRunStore
from app.flow.cost_ledger import CostLedger
from app.flow.online_cost_coordinator import CostBinding, OnlineCostCoordinator
from app.flow.online_execution_store import OnlineExecutionStore
from app.flow.online_execution_contract import ExecutionBinding
from app.flow.online_execution_barrier import OnlineExecutionBarrier

NOW=datetime(2026,12,11,tzinfo=timezone.utc)


def fixture(root,*,create):
    from app.flow.online_execution_controller import OnlineExecutionController, ExecutionRequest, reservation_reference
    barrier=make_test_domain(root) if create else OnlineExecutionBarrier(root)
    approvals=OnlineApprovalStore(root/'domain_approval')
    runs=OnlineRunStore(root/'domain_run')
    plan=OnlinePlan('local_fixture','project','a'*64,'session',('browser',))
    request=PreflightRequest('approval',1,'local_fixture','project','a'*64,'session',('browser',))
    spec=canonical(dict(schema_version=1,plan=asdict(plan),request=asdict(request),settings={'fixture':'fixed'}))
    spec_hash=hashlib.sha256(spec.encode()).hexdigest()
    if create:
        approvals.save(OnlineApproval('approval','local_fixture','project','a'*64,'session',1,
            '2026-12-10T00:00:00+00:00','2026-12-12T00:00:00+00:00',schema_version=2,
            browser=True,approved_max_cost='2',approved_currency='TEST_CREDIT',generation_spec_hash=spec_hash),
            expected_revision=0)
    pid=run_online_prepare(store=approvals,plan=plan,request=request,clock=lambda:NOW).plan_id
    cost=CostBinding('online_job','logical_job',pid,plan,request,'TEST_CREDIT','2','2')
    ledger=CostLedger(root/'domain_ledger',currency='TEST_CREDIT',total_limit='10',create=create,clock=lambda:NOW)
    coordinator=OnlineCostCoordinator(root/'domain_coordinator',run_store=runs,ledger=ledger,
        approval_store=approvals,create=create,clock=lambda:NOW)
    executions=OnlineExecutionStore(root/'domain_execution')
    if create: executions.initialize()
    reference=reservation_reference(domain_id=barrier.domain_id,ledger_directory=ledger.directory,
                                    cost_binding=cost)
    binding=ExecutionBinding('logical_job','online_job',pid,'approval',1,reference,spec_hash,
                             'attempt_1','2','2','TEST_CREDIT','TEST_CREDIT')
    operation=ExecutionRequest(cost,binding,spec)
    controller=OnlineExecutionController(barrier=barrier,approval_store=approvals,run_store=runs,
        ledger=ledger,coordinator=coordinator,execution_store=executions,clock=lambda:NOW)
    return controller,operation,approvals,runs,ledger,coordinator,executions


def child_run(root,queue=None,gate=None,crash=False):
    try:
        if gate is not None: gate.wait(20)
        controller,request,_,_,_,_,executions=fixture(Path(root),create=False)
        if crash:
            original=executions.consume_attempt
            def consume(*args,**kwargs):
                original(*args,**kwargs)
                os._exit(73)
            executions.consume_attempt=consume
        result=controller.execute(request)
        if queue is not None: queue.put((result.status,result.executed,result.submission_allowed,result.code))
    except Exception as error:
        if queue is not None: queue.put(('busy' if 'BUSY' in str(error) else 'error',False,False,'CONTROLLER_BARRIER_BUSY'))
        else: raise


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve()
        (self.controller,self.request,self.approvals,self.runs,self.ledger,self.coordinator,
         self.executions)=fixture(self.root,create=True)

    def test_normal_internal_consumption_and_state_vector(self):
        result=self.controller.execute(self.request)
        self.assertEqual(result.status,'internal_consumed',result.code)
        self.assertTrue(result.attempt_consumed)
        self.assertFalse(result.executed); self.assertFalse(result.submission_allowed)
        self.assertEqual(self.ledger.get('online_job').state,'submission_unknown')
        self.assertEqual(self.runs.get('online_job').state,'submitted_unknown')
        self.assertEqual(self.coordinator.get('online_job').phase,'execution_consumed')
        self.assertEqual(self.executions.get('logical_job').revision,4)
        self.assertEqual(result.contract_revision,4)

    def test_duplicate_and_response_loss_do_not_consume_again(self):
        self.controller.execute(self.request)  # Deliberately discard acknowledgement.
        restarted=fixture(self.root,create=False)[0]
        with patch.object(self.executions,'consume_attempt',side_effect=AssertionError('consume')):
            result=self.controller.execute(self.request)
        self.assertEqual(result.status,'already_consumed')
        self.assertEqual(restarted.inspect(self.request).status,'already_consumed')
        self.assertEqual(self.executions.verify_integrity().consumption_count,1)

    def test_other_attempt_does_not_poison_original(self):
        self.controller.execute(self.request)
        before=self.coordinator.path.read_bytes()
        different=replace(self.request,execution_binding=replace(self.request.execution_binding,submission_attempt_id='attempt_2'))
        result=self.controller.execute(different)
        self.assertEqual(result.status,'denied')
        self.assertEqual(before,self.coordinator.path.read_bytes())
        self.assertTrue(self.executions.get('logical_job').attempt_consumed)

    def test_cost_and_currency_mismatch_before_writes(self):
        for fields in ({'approved_max_cost':'3'},{'reservation_amount':'1'},
                       {'approved_currency':'USD'},{'cost_reservation_id':'wrong'}):
            with self.subTest(fields=fields):
                request=replace(self.request,execution_binding=replace(self.request.execution_binding,**fields))
                self.assertEqual(self.controller.execute(request).status,'denied')
        self.assertEqual(self.ledger.balance().reserved,'0')
        self.assertFalse(self.runs.path.exists())

    def test_revoked_and_revision_changed_denied(self):
        self.approvals.revoke('approval',expected_revision=1)
        result=self.controller.execute(self.request)
        self.assertEqual(result.code,'ONLINE_APPROVAL_REVOKED')
        self.assertEqual(self.ledger.balance().reserved,'0')

    def test_missing_cost_scope_is_not_caller_approval(self):
        grant=self.approvals.load('approval')
        self.approvals.save(replace(grant,revision=2,schema_version=1,
            approved_max_cost='',approved_currency='',generation_spec_hash=''),expected_revision=1)
        updated=replace(self.request.cost_binding,request=replace(self.request.cost_binding.request,expected_revision=2))
        # Still denied; a supplied ExecutionBinding amount is never authority.
        result=self.controller.execute(replace(self.request,cost_binding=updated))
        self.assertEqual(result.status,'denied')
        self.assertEqual(self.ledger.balance().reserved,'0')

    def fresh(self,name):
        root=self.root/name; root.mkdir()
        return fixture(root,create=True)

    def test_revision_changed_without_revocation(self):
        self.approvals.save(replace(self.approvals.load('approval'),revision=2),expected_revision=1)
        self.assertEqual(self.controller.execute(self.request).code,'ONLINE_REVISION_MISMATCH')
        self.assertEqual(self.executions.verify_integrity().consumption_count,0)

    def test_spec_and_plan_changes_are_denied(self):
        changed=replace(self.request,cost_binding=replace(self.request.cost_binding,
            plan=replace(self.request.cost_binding.plan,session_id='other')))
        self.assertEqual(self.controller.execute(changed).status,'denied')
        spec=__import__('json').loads(self.request.generation_spec_json)
        spec['settings']={'fixture':'changed'}
        changed=replace(self.request,generation_spec_json=canonical(spec))
        self.assertEqual(self.controller.execute(changed).code,'CONTROLLER_SPEC_MISMATCH')

    def test_legacy_approval_with_consistent_request_requires_cost_scope(self):
        from app.flow.online_execution_controller import ExecutionRequest, reservation_reference
        old=self.approvals.load('approval')
        self.approvals.save(replace(old,schema_version=1,revision=2,approved_max_cost='',
            approved_currency='',generation_spec_hash=''),expected_revision=1)
        request=replace(self.request.cost_binding.request,expected_revision=2)
        cost=replace(self.request.cost_binding,request=request,
            plan_id=run_online_prepare(store=self.approvals,plan=self.request.cost_binding.plan,
                request=request,clock=lambda:NOW).plan_id)
        spec=canonical(dict(schema_version=1,plan=asdict(cost.plan),request=asdict(request),settings={}))
        binding=replace(self.request.execution_binding,approval_revision=2,plan_id=cost.plan_id,
            generation_spec_hash=hashlib.sha256(spec.encode()).hexdigest(),
            cost_reservation_id=reservation_reference(domain_id=self.controller.barrier.domain_id,
                ledger_directory=self.ledger.directory,cost_binding=cost))
        result=self.controller.execute(ExecutionRequest(cost,binding,spec))
        self.assertEqual(result.code,'CONTROLLER_COST_APPROVAL_REQUIRED')
        self.assertFalse(self.runs.path.exists())

    def test_unowned_reservation_never_adopted(self):
        self.ledger.reserve('online_job',amount='2',max_cost='2',reason='someone_else')
        self.assertEqual(self.controller.execute(self.request).status,'denied')
        self.assertEqual(self.executions.verify_integrity().consumption_count,0)
        self.assertFalse(self.runs.path.exists())

    def test_cost_scope_written_before_reservation(self):
        import json
        original=self.ledger.reserve
        def reserve(*args,**kwargs):
            rows=json.loads(self.coordinator.path.read_text())['events']
            self.assertEqual(rows[-1]['record']['phase'],'reservation_pending')
            self.assertEqual(rows[0]['record']['execution_scope'],canonical(asdict(self.request.execution_binding)))
            return original(*args,**kwargs)
        with patch.object(self.ledger,'reserve',side_effect=reserve):
            self.assertEqual(self.controller.execute(self.request).status,'internal_consumed')

    def test_early_scoped_review_never_creates_legacy_binding(self):
        import json
        from app.flow.online_cost_coordinator import _Review
        with patch.object(self.coordinator,'_approve',side_effect=_Review('ONLINE_COST_APPROVAL_DENIED')):
            result=self.controller.execute(self.request)
        document=json.loads(self.coordinator.path.read_text())
        self.assertTrue(document['events'])
        self.assertEqual(document['events'][0]['record'].get('execution_scope'),
                         canonical(asdict(self.request.execution_binding)))
        self.assertFalse(result.executed)
        self.assertEqual(self.ledger.balance().reserved,'0')

    def test_domain_mismatch_is_denied_before_writes(self):
        other=self.fresh('other')
        self.controller.executions=other[-1]
        result=self.controller.execute(self.request)
        self.assertEqual(result.status,'denied')
        self.assertEqual(result.code,'CONTROLLER_DOMAIN_MISMATCH')
        self.assertFalse(self.runs.path.exists())

    def test_each_store_operation_before_after_failure(self):
        targets=(('runs','register'),('ledger','reserve'),('ledger','mark_submitted'),
                 ('runs','transition'),('executions','register'),('coordinator','mark_execution_consumed'))
        for index,(kind,method) in enumerate(targets):
            for after in (False,True):
                with self.subTest(kind=kind,method=method,after=after):
                    c,q,_,runs,ledger,coordinator,executions=self.fresh('failure_'+str(index)+str(after))
                    store={'runs':runs,'ledger':ledger,'coordinator':coordinator,'executions':executions}[kind]
                    original=getattr(store,method)
                    def failed(*args,**kwargs):
                        if after: original(*args,**kwargs)
                        raise OSError('private-secret-path')
                    with patch.object(store,method,side_effect=failed): result=c.execute(q)
                    self.assertNotIn('private-secret',repr(result))
                    self.assertFalse(result.executed or result.submission_allowed)
                    self.assertFalse(result.retryable)
                    with patch.object(executions,'consume_attempt',side_effect=AssertionError('consume during recovery')):
                        recovered=c.recover(q)
                    self.assertFalse(recovered.executed or recovered.submission_allowed)
                    self.assertLessEqual(executions.verify_integrity().consumption_count,1)
                    if kind=='runs' and method=='register' and not after:
                        self.assertEqual(recovered.status,'not_started')
                        self.assertFalse(runs.path.exists())
                        self.assertEqual(ledger.balance().reserved,'0')
                    else:
                        self.assertIn(recovered.status,('manual_review_required','consumed_reconciled','already_consumed'))

    def test_each_coordinator_persistence_boundary(self):
        phases=('bound','reservation_pending','reserved','ledger_intent_pending',
                'ledger_intent_recorded','run_intent_pending','intent_recorded',
                'execution_consumption_pending','execution_consumed')
        for index,phase in enumerate(phases):
            for after in (False,True):
                with self.subTest(phase=phase,after=after):
                    c,q,_,runs,ledger,coordinator,executions=self.fresh('checkpoint_'+str(index)+str(after))
                    original=coordinator._save; fired=[]
                    def save(document):
                        if document['events'][-1]['record']['phase']==phase and not fired:
                            fired.append(True)
                            if after: original(document)
                            raise OSError('checkpoint failure')
                        return original(document)
                    with patch.object(coordinator,'_save',side_effect=save): result=c.execute(q)
                    self.assertEqual(fired,[True])
                    self.assertFalse(result.executed or result.submission_allowed)
                    with patch.object(executions,'consume_attempt',side_effect=AssertionError('reconsume')):
                        recovered=c.recover(q)
                    count=executions.verify_integrity().consumption_count
                    self.assertEqual(count,1 if phase=='execution_consumed' else 0)
                    self.assertFalse(recovered.executed or recovered.submission_allowed)
                    if count:
                        self.assertIn(recovered.status,('already_consumed','consumed_reconciled'))
                    else:
                        self.assertEqual(recovered.status,'manual_review_required')

    def test_expiry_before_consume_preserves_reservation(self):
        original=self.coordinator.mark_execution_pending
        def pending(*args,**kwargs):
            result=original(*args,**kwargs)
            self.controller.clock=lambda:datetime(2026,12,13,tzinfo=timezone.utc)
            return result
        with patch.object(self.coordinator,'mark_execution_pending',side_effect=pending), \
             patch.object(self.executions,'consume_attempt',side_effect=AssertionError('expired consume')):
            result=self.controller.execute(self.request)
        self.assertEqual(result.code,'ONLINE_APPROVAL_EXPIRED')
        self.assertEqual(self.ledger.balance().reserved,'2')
        self.assertFalse(self.executions.get('logical_job').attempt_consumed)

    def test_billing_limit_exceeded_keeps_no_consumption(self):
        self.ledger.reserve('other_job',amount='9',max_cost='9',reason='other')
        result=self.controller.execute(self.request)
        self.assertNotEqual(result.status,'internal_consumed')
        self.assertEqual(self.executions.verify_integrity().consumption_count,0)
        self.assertEqual(self.ledger.balance().reserved,'9')

    def test_unknown_query_failure_is_not_reported_unconsumed(self):
        with patch.object(self.executions,'get',side_effect=OSError('unknown disk')):
            result=self.controller.execute(self.request)
        self.assertEqual(result.status,'outcome_unknown')
        self.assertIsNone(result.attempt_consumed)

    def test_unknown_consumption_marker_stays_unknown_in_result(self):
        from app.flow.online_execution_contract import OnlineExecutionContract
        unknown=OnlineExecutionContract.prepare(self.request.execution_binding,ledger_revision=1).require_manual_review(
            'EXECUTION_CONSUMPTION_UNVERIFIED',consumption_unknown=True)
        current=dict(execution=unknown,coordination=None,ledger=None,run=None)
        result=self.controller._result(self.request,current,'manual_review_required','CONTROLLER_REVIEW','inspect')
        self.assertIsNone(result.attempt_consumed)
        self.assertEqual(result.commit_outcome,'unknown')

    def test_barrier_exit_failure_after_commit_has_unknown_outcome(self):
        from app.flow.online_execution_barrier import BarrierError
        original=self.controller.barrier.hold
        @contextmanager
        def exit_failure():
            with original(): yield
            raise BarrierError('injected exit failure')
        with patch.object(self.controller.barrier,'hold',side_effect=exit_failure):
            result=self.controller.execute(self.request)
        self.assertEqual(result.status,'outcome_unknown')
        self.assertTrue(result.recovery_available)
        self.assertTrue(self.executions.get('logical_job').attempt_consumed)
        self.assertEqual(self.controller.inspect(self.request).status,'already_consumed')

    def test_consumed_with_inconsistent_run_needs_review_not_reconsume(self):
        self.controller.execute(self.request)
        self.runs.transition('online_job','submitted_confirmed',expected_record_revision=2)
        with patch.object(self.executions,'consume_attempt',side_effect=AssertionError('consume')):
            result=self.controller.inspect(self.request)
        self.assertEqual(result.status,'manual_review_required')
        self.assertTrue(result.attempt_consumed)

    def test_legacy_coordinator_cannot_modify_scoped_controller_record(self):
        self.controller.execute(self.request)
        before=self.coordinator.path.read_bytes()
        self.coordinator.coordinate(self.request.cost_binding)
        self.coordinator.recover(self.request.cost_binding)
        self.coordinator.settle_local(self.request.cost_binding,actual_cost='1',evidence_id='receipt')
        self.assertEqual(self.coordinator.path.read_bytes(),before)
        self.assertEqual(self.ledger.get('online_job').state,'submission_unknown')

    def test_execution_query_io_failure_keeps_link_recoverable(self):
        from app.flow.online_execution_store import ExecutionStoreError
        original=self.coordinator.mark_execution_consumed
        def fail_read(*args,**kwargs):
            with patch.object(self.executions,'get',side_effect=ExecutionStoreError('EXECUTION_STORE_IO_OR_DATA_ERROR')):
                return original(*args,**kwargs)
        with patch.object(self.coordinator,'mark_execution_consumed',side_effect=fail_read):
            result=self.controller.execute(self.request)
        self.assertEqual(result.status,'consumed_link_pending')
        self.assertEqual(self.coordinator.get('online_job').phase,'execution_consumption_pending')
        self.assertEqual(self.controller.recover(self.request).status,'consumed_reconciled')

    def test_other_attempt_after_partial_write_cannot_resume(self):
        with patch.object(self.executions,'consume_attempt',side_effect=OSError('before consume')):
            self.controller.execute(self.request)
        before=self.coordinator.path.read_bytes()
        request=replace(self.request,execution_binding=replace(self.request.execution_binding,submission_attempt_id='attempt_2'))
        self.assertEqual(self.controller.execute(request).status,'denied')
        self.assertEqual(self.coordinator.path.read_bytes(),before)
        self.assertFalse(self.executions.get('logical_job').attempt_consumed)

    def test_cost_scope_versioning_and_generation_block(self):
        from app.flow.online_approval import ApprovalError
        from app.flow.online_policy import OnlinePolicy, OnlinePolicyDenied
        grant=self.approvals.load('approval')
        self.assertEqual(OnlineApproval.from_json(grant.to_json()),grant)
        for values in ({'approved_max_cost':'2.0'},{'approved_max_cost':2},
                       {'approved_max_cost':'0'},{'approved_currency':'usd'},
                       {'generation_spec_hash':'invalid'},{'schema_version':3}):
            with self.subTest(values=values),self.assertRaises(ApprovalError): replace(grant,**values)
        legacy=replace(grant,schema_version=1,approved_max_cost='',approved_currency='',generation_spec_hash='')
        self.assertNotIn('approved_max_cost',legacy.to_dict())
        self.assertEqual(OnlineApproval.from_json(legacy.to_json()),legacy)
        with self.assertRaises(ApprovalError):
            OnlineApproval.from_dict({**legacy.to_dict(),'approved_max_cost':'2'})
        with self.assertRaises(OnlinePolicyDenied) as caught:
            OnlinePolicy().require(replace(grant,generation=True),'generation',service=grant.service,
                project_id=grant.project_id,task_key=grant.task_key,session_id=grant.session_id,
                revision=grant.revision,now=NOW)
        self.assertEqual(str(caught.exception),'ONLINE_COST_CONTROL_REQUIRED')

    def test_revocation_cannot_interleave_after_approval_read(self):
        from app.flow.state_store import StoreBusy
        original=self.approvals.load
        outcomes=[]
        def load(*args,**kwargs):
            value=original(*args,**kwargs)
            if not outcomes:
                def revoke():
                    try: self.approvals.revoke('approval',expected_revision=1)
                    except StoreBusy: outcomes.append('busy')
                thread=threading.Thread(target=revoke); thread.start(); thread.join(10)
                self.assertFalse(thread.is_alive())
            return value
        with patch.object(self.approvals,'load',side_effect=load): result=self.controller.execute(self.request)
        self.assertEqual(result.status,'internal_consumed')
        self.assertEqual(outcomes,['busy'])
        self.approvals.revoke('approval',expected_revision=1)
        self.assertEqual(self.controller.execute(self.request).status,'denied')

    def test_process_exit_after_consume_recovers_link_only(self):
        context=multiprocessing.get_context('spawn')
        process=context.Process(target=child_run,args=(str(self.root),None,None,True))
        process.start(); process.join(40)
        if process.is_alive(): process.terminate(); process.join(5); self.fail('child timeout')
        self.assertEqual(process.exitcode,73)
        self.assertTrue(self.executions.get('logical_job').attempt_consumed)
        self.assertEqual(self.coordinator.get('online_job').phase,'execution_consumption_pending')
        with patch.object(self.executions,'consume_attempt',side_effect=AssertionError('resubmit')):
            result=self.controller.recover(self.request)
        self.assertEqual(result.status,'consumed_reconciled',result.code)
        self.assertEqual(self.executions.verify_integrity().consumption_count,1)

    def test_consume_error_before_and_after_commit(self):
        original=self.executions.consume_attempt
        def after(*args,**kwargs): original(*args,**kwargs); raise OSError('lost acknowledgement')
        with patch.object(self.executions,'consume_attempt',side_effect=after):
            result=self.controller.execute(self.request)
        self.assertTrue(result.attempt_consumed)
        self.assertEqual(result.status,'consumed_link_pending')
        self.assertEqual(self.controller.recover(self.request).status,'consumed_reconciled')

    def test_unconsumed_recovery_never_consumes_automatically(self):
        with patch.object(self.executions,'consume_attempt',side_effect=OSError('before commit')):
            result=self.controller.execute(self.request)
        self.assertFalse(result.attempt_consumed)
        with patch.object(self.executions,'consume_attempt',side_effect=AssertionError('consume')):
            result=self.controller.recover(self.request)
        self.assertEqual(result.status,'manual_review_required')
        self.assertFalse(self.executions.get('logical_job').attempt_consumed)
        self.assertEqual(self.ledger.balance().reserved,'2')

    def test_multi_process_has_one_internal_consumer(self):
        context=multiprocessing.get_context('spawn'); gate=context.Event(); queue=context.Queue()
        processes=[context.Process(target=child_run,args=(str(self.root),queue,gate)) for _ in range(3)]
        try:
            for process in processes: process.start()
            gate.set()
            results=[queue.get(timeout=45) for _ in processes]
            for process in processes: process.join(10); self.assertEqual(process.exitcode,0)
            self.assertEqual(sum(row[0]=='internal_consumed' for row in results),1,results)
            self.assertTrue(all(row[0] in ('internal_consumed','already_consumed','busy')
                or row[0]=='denied' and row[3]=='CONTROLLER_BARRIER_BUSY' for row in results),results)
            self.assertFalse(any(row[1] or row[2] for row in results))
            self.assertEqual(self.executions.verify_integrity().consumption_count,1)
        finally:
            for process in processes:
                if process.is_alive(): process.terminate(); process.join(5)
            queue.close()

    def test_inner_lock_inversion_is_safe_denial(self):
        with self.runs.job_lock('online_job'): result=self.controller.execute(self.request)
        self.assertEqual(result.code,'CONTROLLER_LOCK_ORDER')
        self.assertFalse(result.retryable)

    def test_prewrite_job_contention_is_retryable_without_consumption(self):
        ready,finish=threading.Event(),threading.Event()
        def owner():
            with self.runs.job_lock('online_job'):
                ready.set(); finish.wait(15)
        thread=threading.Thread(target=owner); thread.start()
        try:
            self.assertTrue(ready.wait(10))
            result=self.controller.execute(self.request)
            self.assertTrue(result.retryable)
            self.assertEqual(result.code,'ONLINE_RUN_STORE_BUSY')
            self.assertFalse(result.attempt_consumed)
            self.assertEqual(self.ledger.balance().reserved,'0')
        finally:
            finish.set(); thread.join(10)
        self.assertFalse(thread.is_alive())

    def test_external_entrypoints_are_never_called(self):
        with patch('socket.socket',side_effect=AssertionError('network')), \
             patch('subprocess.Popen',side_effect=AssertionError('process')), \
             patch('app.flow.online_browser_port.OnlineBrowserPort.start',side_effect=AssertionError('browser')), \
             patch.object(self.coordinator,'submit',side_effect=AssertionError('submit')), \
             patch.object(self.ledger,'settle',side_effect=AssertionError('settlement')):
            result=self.controller.execute(self.request)
        self.assertEqual(result.status,'internal_consumed')


if __name__=='__main__': unittest.main()
