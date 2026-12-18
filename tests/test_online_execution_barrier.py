"""Real local thread/process barrier tests; no external execution."""
import json
import multiprocessing
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch


ROLES=('approval','ledger','run','coordinator','execution')


def make_test_domain(root, **overrides):
    """Explicit isolated fixture setup; no monkeypatch or unbound-write escape."""
    from app.flow.online_execution_barrier import OnlineExecutionBarrier
    root=Path(root).resolve()
    paths={role:Path(overrides.get(role,root/('domain_'+role))) for role in ROLES}
    for path in paths.values(): path.mkdir(exist_ok=True)
    return OnlineExecutionBarrier.initialize(root,stores=paths,purpose='test')


def child_hold(root, ready, finish):
    from app.flow.online_execution_barrier import OnlineExecutionBarrier
    with OnlineExecutionBarrier(Path(root)).hold():
        ready.set()
        if not finish.wait(15): raise RuntimeError('test timeout')


def child_try(root, queue):
    from app.flow.online_execution_barrier import OnlineExecutionBarrier, BarrierBusy
    try:
        with OnlineExecutionBarrier(Path(root)).hold(): queue.put('entered')
    except BarrierBusy: queue.put('busy')


def child_writer(directory, queue):
    from app.flow.online_approval_store import OnlineApprovalStore
    from app.flow.state_store import StoreBusy
    try:
        OnlineApprovalStore(Path(directory)).revoke('approval',expected_revision=1)
        queue.put('revoked')
    except StoreBusy: queue.put('busy')


class BarrierTests(unittest.TestCase):
    def setUp(self):
        from app.flow.online_execution_barrier import OnlineExecutionBarrier
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve()
        self.stores={role:self.root/role for role in ROLES}
        for path in self.stores.values(): path.mkdir()
        self.barrier=OnlineExecutionBarrier.initialize(self.root,stores=self.stores,purpose='test')

    def test_missing_binding_never_created_by_lookup(self):
        from app.flow.online_execution_barrier import writer_guard, BarrierError
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory).resolve()
            with self.assertRaises(BarrierError):
                with writer_guard(path,'approval'): self.fail('unbound writer admitted')
            self.assertEqual(list(path.iterdir()),[])

    def test_reentry_and_new_instance_share_same_domain(self):
        from app.flow.online_execution_barrier import OnlineExecutionBarrier, writer_guard
        with self.barrier.hold():
            with OnlineExecutionBarrier(self.root).hold():
                with writer_guard(self.stores['approval'],'approval'): pass

    def test_thread_contention_and_release(self):
        from app.flow.online_execution_barrier import OnlineExecutionBarrier, BarrierBusy
        results=[]
        def contender():
            try:
                with OnlineExecutionBarrier(self.root).hold(): results.append('entered')
            except BarrierBusy: results.append('busy')
        with self.barrier.hold():
            thread=threading.Thread(target=contender); thread.start(); thread.join(5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(results,['busy'])
        contender()
        self.assertEqual(results,['busy','entered'])

    def test_process_contention_and_normal_release(self):
        context=multiprocessing.get_context('spawn')
        queue=context.Queue()
        process=context.Process(target=child_try,args=(str(self.root),queue))
        try:
            with self.barrier.hold():
                process.start()
                self.assertEqual(queue.get(timeout=15),'busy')
                process.join(10); self.assertEqual(process.exitcode,0)
            with self.barrier.hold(): pass
        finally:
            if process.is_alive(): process.terminate(); process.join(5)
            queue.close()

    def test_terminated_owner_releases_os_lock(self):
        context=multiprocessing.get_context('spawn')
        ready,finish=context.Event(),context.Event()
        process=context.Process(target=child_hold,args=(str(self.root),ready,finish))
        process.start()
        try:
            self.assertTrue(ready.wait(15))
            process.terminate(); process.join(10)
            self.assertFalse(process.is_alive())
            with self.barrier.hold(): pass
        finally:
            if process.is_alive(): process.terminate(); process.join(5)

    def test_wrong_role_or_directory_denied(self):
        from app.flow.online_execution_barrier import writer_guard, BarrierError
        with self.assertRaises(BarrierError):
            with writer_guard(self.stores['run'],'approval'): pass
        unknown=self.root/'unknown'; unknown.mkdir()
        with self.assertRaises(BarrierError):
            with writer_guard(unknown,'run'): pass

    def test_corrupt_binding_denied(self):
        from app.flow.online_execution_barrier import BarrierError
        self.barrier.manifest_path.write_text('{}',encoding='utf-8')
        with self.assertRaises(BarrierError):
            with self.barrier.hold(): pass

    def test_missing_lock_not_recreated(self):
        from app.flow.online_execution_barrier import BarrierError
        self.barrier.lock_path.unlink()
        with self.assertRaises(BarrierError):
            with self.barrier.hold(): pass
        self.assertFalse(self.barrier.lock_path.exists())

    def test_access_failure_closed_and_recoverable(self):
        from app.flow.online_execution_barrier import BarrierError
        with patch('app.flow.online_execution_barrier._open_lock',side_effect=PermissionError('secret path')):
            with self.assertRaises(BarrierError) as caught:
                with self.barrier.hold(): pass
            self.assertNotIn('secret',str(caught.exception))
        with self.barrier.hold(): pass

    def test_inner_lock_inversion_rejected(self):
        from app.flow.online_execution_barrier import inner_lock_scope, BarrierError
        with inner_lock_scope():
            with self.assertRaises(BarrierError):
                with self.barrier.hold(): pass
        with self.barrier.hold(), inner_lock_scope(), self.barrier.hold(): pass

    def test_existing_initialization_is_idempotent_not_rebinding(self):
        from app.flow.online_execution_barrier import OnlineExecutionBarrier, BarrierError
        before=self.barrier.manifest_path.read_bytes()
        OnlineExecutionBarrier.initialize(self.root,stores=self.stores,purpose='test')
        self.assertEqual(self.barrier.manifest_path.read_bytes(),before)
        replacement=self.root/'replacement'; replacement.mkdir()
        with self.assertRaises(BarrierError):
            OnlineExecutionBarrier.initialize(self.root,stores={**self.stores,'run':replacement},purpose='test')
        self.assertEqual(self.barrier.manifest_path.read_bytes(),before)

    def test_body_exception_meaning_preserved_and_lock_released(self):
        from app.flow.online_execution_barrier import writer_guard
        error=ValueError('caller validation failed')
        with self.assertRaises(ValueError) as caught:
            with writer_guard(self.stores['run'],'run'): raise error
        self.assertIs(caught.exception,error)
        with self.barrier.hold(): pass

    def test_test_domain_cannot_be_production(self):
        from app.flow.online_execution_barrier import BarrierError
        with self.assertRaises(BarrierError): self.barrier.require_production()

    def test_nonproduction_ancestor_cannot_bootstrap_production(self):
        from app.flow.online_execution_barrier import OnlineExecutionBarrier, BarrierError
        root=self.root/'nested'; root.mkdir()
        paths={role:root/role for role in ROLES}
        for path in paths.values(): path.mkdir()
        with self.assertRaises(BarrierError):
            OnlineExecutionBarrier.initialize(root,stores=paths,purpose='production')
        self.assertFalse((root/'.online-execution-domain.json').exists())

    def test_nested_domain_cannot_shadow_parent_store(self):
        from app.flow.online_execution_barrier import writer_guard, BarrierError
        root=self.stores['run']/'nested'; root.mkdir()
        with self.assertRaises(BarrierError):
            make_test_domain(root)
        self.assertFalse((root/'.online-execution-domain.json').exists())

    def test_disjoint_nested_diagnostic_domain(self):
        from app.flow.online_execution_barrier import writer_guard
        root=self.root/'diagnostic'; root.mkdir()
        make_test_domain(root)
        with writer_guard(root/'domain_run','run'): pass


class WriterIntegrationTests(unittest.TestCase):
    def setUp(self):
        from datetime import datetime, timezone
        from app.flow.online_approval import OnlineApproval
        from app.flow.online_approval_store import OnlineApprovalStore
        from app.flow.online_run_store import OnlineRunStore
        from app.flow.online_runner import OnlinePlan, run_online_prepare
        from app.flow.online_preflight import PreflightRequest
        from app.flow.cost_ledger import CostLedger
        from app.flow.online_cost_coordinator import OnlineCostCoordinator, CostBinding
        from app.flow.online_execution_store import OnlineExecutionStore
        from test_online_execution_store import contract
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve()
        self.barrier=make_test_domain(self.root)
        self.paths={role:self.root/('domain_'+role) for role in ROLES}
        self.now=datetime(2026,12,11,tzinfo=timezone.utc)
        self.approvals=OnlineApprovalStore(self.paths['approval'])
        self.grant=OnlineApproval('approval','service','project','a'*64,'session',1,
            '2026-12-10T00:00:00+00:00','2026-12-12T00:00:00+00:00',browser=True)
        self.approvals.save(self.grant,expected_revision=0)
        self.runs=OnlineRunStore(self.paths['run'])
        self.plan=OnlinePlan('service','project','a'*64,'session',('browser',))
        self.request=PreflightRequest('approval',1,'service','project','a'*64,'session',('browser',))
        prepared=run_online_prepare(store=self.approvals,run_store=self.runs,job_id='job',
            plan=self.plan,request=self.request,clock=lambda:self.now)
        self.assertEqual(prepared.status,'prepare_only')
        self.record=self.runs.get('job')
        self.ledger=CostLedger(self.paths['ledger'],currency='USD',total_limit='20',create=True,clock=lambda:self.now)
        self.coordinator=OnlineCostCoordinator(self.paths['coordinator'],run_store=self.runs,
            ledger=self.ledger,approval_store=self.approvals,create=True,clock=lambda:self.now)
        self.binding=CostBinding('job','logical',prepared.plan_id,self.plan,self.request,'USD','2','2')
        self.executions=OnlineExecutionStore(self.paths['execution']); self.executions.initialize()
        self.contract=contract(); self.executions.register(self.contract)

    def calls(self):
        return {
            'approval.save':lambda:self.approvals.save(self.grant,expected_revision=0),
            'approval.revoke':lambda:self.approvals.revoke('approval',expected_revision=1),
            'ledger.reserve':lambda:self.ledger.reserve('cost',amount='2',max_cost='2',reason='test'),
            'ledger.mark_submitted':lambda:self.ledger.mark_submitted('cost',expected_revision=1,reason='test'),
            'ledger.mark_uncertain':lambda:self.ledger.mark_uncertain('cost',expected_revision=1,reason='test'),
            'ledger.release':lambda:self.ledger.release('cost',expected_revision=1,reason='test'),
            'ledger.settle':lambda:self.ledger.settle('cost',actual_cost='1',evidence_id='evidence',expected_revision=1,reason='test'),
            'run.register':lambda:self.runs.register(self.record,reuse_prepared=True),
            'run.transition':lambda:self.runs.transition('job','submitted_unknown',expected_record_revision=1),
            'execution.initialize':self.executions.initialize,
            'execution.register':lambda:self.executions.register(self.contract),
            'execution.consume_attempt':lambda:self.executions.consume_attempt('logical_1',expected_revision=3,
                scope=self.contract.binding,submission_attempt_id='attempt_1'),
        }

    def test_every_public_writer_rejects_missing_binding(self):
        self.barrier.manifest_path.rename(self.root/'removed_manifest')
        for name,call in self.calls().items():
            with self.subTest(name=name),self.assertRaises(ValueError) as caught: call()
            self.assertIn('BARRIER',str(caught.exception))
        for call in (self.coordinator.coordinate,self.coordinator.recover,self.coordinator.settle_local):
            args=dict(actual_cost='1',evidence_id='receipt') if call.__name__=='settle_local' else {}
            result=call(self.binding,**args)
            self.assertFalse(result.executed); self.assertIsNone(result.record)

    def test_public_writers_contend_across_stores(self):
        errors=[]
        def worker():
            for name,call in self.calls().items():
                try: call()
                except Exception as error: errors.append((name,str(error)))
        with self.barrier.hold():
            thread=threading.Thread(target=worker); thread.start(); thread.join(10)
            self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors),len(self.calls()),errors)
        self.assertTrue(all('BUSY' in error for _,error in errors),errors)

    def test_same_thread_real_store_reentry_and_coordinator_order(self):
        with self.barrier.hold():
            self.runs.register(self.record,reuse_prepared=True)
            self.executions.register(self.contract)
            result=self.coordinator.coordinate(self.binding)
            self.assertEqual(result.status,'intent_recorded',result.code)
            self.assertTrue(self.executions.consume_attempt('logical_1',expected_revision=3,
                scope=self.contract.binding,submission_attempt_id='attempt_1').changed)

    def test_actual_job_lock_inversion_denied_without_mutation(self):
        with self.runs.job_lock('job'):
            with self.assertRaises(ValueError) as caught:
                self.approvals.revoke('approval',expected_revision=1)
        self.assertIn('LOCK_ORDER',str(caught.exception))
        self.assertFalse(self.approvals.load('approval').revoked)

    def test_all_writers_wrong_binding_leave_data_unchanged(self):
        import hashlib
        data=json.loads(self.barrier.manifest_path.read_text())
        paths=[data['stores'][role] for role in ROLES]
        data['stores']={role:paths[(index+1)%len(paths)] for index,role in enumerate(ROLES)}
        data['sha256']=hashlib.sha256(json.dumps({k:v for k,v in data.items() if k!='sha256'},
            sort_keys=True,separators=(',',':'),ensure_ascii=True).encode()).hexdigest()
        self.barrier.manifest_path.write_text(json.dumps(data))
        for name in self.calls():
            with self.subTest(name=name),self.assertRaises(ValueError): self.calls()[name]()

    def test_mutable_directory_cannot_retarget_writer_domain(self):
        original=self.approvals.path.read_bytes()
        other=self.root/'other'; other.mkdir()
        make_test_domain(other)
        self.approvals.directory=other/'domain_approval'
        with self.assertRaises(ValueError): self.approvals.revoke('approval',expected_revision=1)
        self.assertEqual(self.approvals.path.read_bytes(),original)

    def test_coordinator_rejects_dependencies_from_other_domain(self):
        from app.flow.online_cost_coordinator import OnlineCostCoordinator, CoordinationError
        other=self.root/'other'; other.mkdir()
        make_test_domain(other)
        with self.assertRaises(CoordinationError):
            OnlineCostCoordinator(other/'domain_coordinator',run_store=self.runs,ledger=self.ledger,
                                  approval_store=self.approvals,create=True)
        self.assertFalse((other/'domain_coordinator'/'online_cost_coordination.json').exists())

    def test_barrier_access_failure_refuses_all_writers(self):
        before={path:path.read_bytes() for path in self.root.rglob('*') if path.is_file()}
        with patch('app.flow.online_execution_barrier._open_lock',side_effect=PermissionError('denied')):
            for name,call in self.calls().items():
                with self.subTest(name=name),self.assertRaises(ValueError) as caught: call()
                self.assertIn('BARRIER',str(caught.exception))
        self.assertEqual(before,{path:path.read_bytes() for path in before})

    def test_initializers_unbound_create_no_store_state(self):
        from app.flow.cost_ledger import CostLedger, LedgerError
        from app.flow.online_cost_coordinator import OnlineCostCoordinator, CoordinationError
        from app.flow.online_execution_store import OnlineExecutionStore, ExecutionStoreError
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory).resolve()
            for name in ('ledger','coordinator','execution'): (root/name).mkdir()
            with self.assertRaises(LedgerError): CostLedger(root/'ledger',currency='USD',total_limit='20',create=True)
            with self.assertRaises(ExecutionStoreError): OnlineExecutionStore(root/'execution').initialize()
            with self.assertRaises(CoordinationError):
                OnlineCostCoordinator(root/'coordinator',run_store=self.runs,ledger=self.ledger,
                    approval_store=self.approvals,create=True)
            self.assertFalse(list(root.rglob('*.json')))
            self.assertFalse(list(root.rglob('*.sqlite3')))

    def test_coordinator_writers_contend_without_checkpoint_changes(self):
        before=self.coordinator.path.read_bytes()
        results=[]
        def worker():
            results.append(self.coordinator.coordinate(self.binding))
            results.append(self.coordinator.recover(self.binding))
            results.append(self.coordinator.settle_local(self.binding,actual_cost='1',evidence_id='receipt'))
        with self.barrier.hold():
            thread=threading.Thread(target=worker); thread.start(); thread.join(10)
            self.assertFalse(thread.is_alive())
        self.assertEqual(len(results),3)
        self.assertTrue(all(result.retryable and not result.executed for result in results))
        self.assertEqual(before,self.coordinator.path.read_bytes())

    def test_actual_writer_process_contention_then_new_instance_success(self):
        context=multiprocessing.get_context('spawn'); queue=context.Queue()
        def attempt(expected):
            process=context.Process(target=child_writer,args=(str(self.paths['approval']),queue))
            process.start()
            try:
                self.assertEqual(queue.get(timeout=15),expected)
                process.join(10); self.assertEqual(process.exitcode,0)
            finally:
                if process.is_alive(): process.terminate(); process.join(5)
        try:
            with self.barrier.hold(): attempt('busy')
            attempt('revoked')
        finally: queue.close()
        self.assertTrue(self.approvals.load('approval').revoked)

    def test_low_level_writes_cannot_acquire_barrier_late(self):
        for store,method in ((self.approvals,'_write'),(self.runs,'_write'),
                             (self.ledger,'_write'),(self.coordinator,'_save')):
            with self.subTest(store=type(store).__name__),self.assertRaises(ValueError) as caught:
                getattr(store,method)({})
            self.assertIn('WRITER_NOT_OWNED',str(caught.exception))


if __name__=='__main__': unittest.main()
