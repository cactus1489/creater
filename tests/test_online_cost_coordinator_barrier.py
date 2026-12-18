"""All Coordinator writers: native domain barriers, synthetic local records only."""
from contextlib import contextmanager
from pathlib import Path
import multiprocessing
import tempfile
import threading
import unittest
from unittest.mock import patch

from test_online_execution_controller import fixture
from test_online_execution_barrier import make_test_domain
from app.flow.online_execution_contract import OnlineExecutionContract
from app.flow.online_execution_store import OnlineExecutionStore, ExecutionStoreError, ExecutionStoreBusy


APIS = ('coordinate', 'recover', 'settle_local', 'coordinate_execution',
        'mark_execution_pending', 'mark_execution_consumed', 'review_execution')
EXPECTED = {
    'coordinate': ('intent_recorded', 7), 'recover': ('intent_recorded', 7),
    'settle_local': ('settled', 9), 'coordinate_execution': ('intent_recorded', 7),
    'mark_execution_pending': ('execution_consumption_pending', 8),
    'mark_execution_consumed': ('execution_consumed', 9),
    'review_execution': ('manual_review_required', 8),
}
DATA_FILES = frozenset(('approvals.json', 'online_runs.json', 'cost_ledger.json',
                        'online_cost_coordination.json', 'executions.sqlite3'))


def snapshot(root):
    return {str(path.relative_to(root)): path.read_bytes()
            for path in root.rglob('*') if path.is_file() and path.name in DATA_FILES}


class Case:
    def __init__(self, root, api, *, create=True):
        self.root, self.api = Path(root), api
        (self.controller, self.request, self.approvals, self.runs, self.ledger,
         self.coordinator, self.executions) = fixture(self.root, create=create)
        self.barrier = self.controller.barrier
        self.cost, self.scope = self.request.cost_binding, self.request.execution_binding
        if not create: return
        from app.flow.online_runner import run_online_prepare
        from test_online_execution_controller import NOW
        prepared = run_online_prepare(store=self.approvals, run_store=self.runs,
            job_id=self.cost.job_id, plan=self.cost.plan, request=self.cost.request, clock=lambda:NOW)
        if prepared.status != 'prepare_only': raise AssertionError(prepared.code)
        if api == 'recover':
            with patch.object(self.ledger, 'reserve', side_effect=OSError('synthetic storage failure')):
                result = self.coordinator.coordinate(self.cost)
            if result.status != 'recovery_required': raise AssertionError(result)
        elif api == 'settle_local':
            self._require_intent(self.coordinator.coordinate(self.cost))
        elif api in ('mark_execution_pending', 'mark_execution_consumed', 'review_execution'):
            self._require_intent(self.coordinator.coordinate_execution(self.cost, self.scope))
            if api != 'review_execution':
                contract = OnlineExecutionContract.prepare(self.scope, ledger_revision=1)
                contract = contract.transition('reserved', expected_revision=1, scope=self.scope)
                contract = contract.transition('submission_intent', expected_revision=2,
                                               scope=self.scope, ledger_revision=2)
                self.executions.register(contract)
                if api == 'mark_execution_consumed':
                    result = self.coordinator.mark_execution_pending(self.cost, self.scope, self.executions)
                    if result.status != 'execution_consumption_pending': raise AssertionError(result)
                    self.executions.consume_attempt(self.scope.logical_job_id, expected_revision=3,
                        scope=self.scope, submission_attempt_id=self.scope.submission_attempt_id)

    @staticmethod
    def _require_intent(result):
        if result.status != 'intent_recorded': raise AssertionError(result)

    def call(self, *, execution_store=None):
        if self.api in ('coordinate', 'recover'):
            return getattr(self.coordinator, self.api)(self.cost)
        if self.api == 'settle_local':
            return self.coordinator.settle_local(self.cost, actual_cost='1', evidence_id='synthetic_receipt')
        if self.api in ('coordinate_execution', 'review_execution'):
            return getattr(self.coordinator, self.api)(self.cost, self.scope)
        return getattr(self.coordinator, self.api)(self.cost, self.scope,
            self.executions if execution_store is None else execution_store)


def child_writer(root, api, ready, go, queue):
    try:
        case = Case(root, api, create=False)  # Open before owner takes the barrier.
        ready.set()
        if not go.wait(25): raise RuntimeError('bounded child gate timeout')
        result = case.call()
        queue.put((result.status, result.retryable, result.record is None,
                   result.executed, result.submission_allowed))
    except Exception as error:
        ready.set(); queue.put(('error', type(error).__name__))


class CoordinatorBarrierTests(unittest.TestCase):
    @contextmanager
    def case(self, api):
        with tempfile.TemporaryDirectory() as directory:
            yield Case(Path(directory).resolve(), api)

    def assert_denied_unchanged(self, case, invoke, *, busy=False):
        before = snapshot(case.root)
        result = invoke()
        self.assertEqual(result.status, 'blocked', result)
        self.assertIsNone(result.record)
        self.assertFalse(result.manual_review_persisted)
        self.assertFalse(result.executed); self.assertFalse(result.submission_allowed)
        if busy: self.assertTrue(result.retryable)
        self.assertEqual(snapshot(case.root), before)
        return result

    def assert_success(self, case, result):
        phase, revision = EXPECTED[case.api]
        self.assertEqual(result.status, phase, result)
        self.assertEqual((result.record.phase, result.record.revision), (phase, revision))
        self.assertFalse(result.executed); self.assertFalse(result.submission_allowed)
        self.assertEqual(case.coordinator.get(case.cost.job_id), result.record)
        balance = case.ledger.balance()
        self.assertEqual((balance.reserved, balance.spent),
                         ('0', '1') if case.api == 'settle_local' else ('2', '0'))
        self.assertEqual(case.runs.get(case.cost.job_id).state, 'submitted_unknown')
        self.assertEqual(case.executions.verify_integrity().consumption_count,
                         1 if case.api == 'mark_execution_consumed' else 0)

    def assert_locks_released(self, case):
        outcomes = []
        def acquire():
            try:
                with case.barrier.hold(), case.coordinator._lock(): outcomes.append('acquired')
            except Exception as error: outcomes.append(type(error).__name__)
        thread = threading.Thread(target=acquire); thread.start(); thread.join(12)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcomes, ['acquired'])

    def test_every_public_writer_fail_closed_and_normal_domain(self):
        for api in APIS:
            with self.subTest(api=api), self.case(api) as case:
                manifest = case.barrier.manifest_path
                removed = manifest.with_suffix('.saved')
                manifest.rename(removed)
                try: self.assert_denied_unchanged(case, case.call)
                finally: removed.rename(manifest)
                original_manifest = manifest.read_bytes()
                manifest.write_text('{}', encoding='utf-8')
                try: self.assert_denied_unchanged(case, case.call)
                finally: manifest.write_bytes(original_manifest)
                with patch('app.flow.online_execution_barrier._open_lock', side_effect=PermissionError('private path')):
                    result = self.assert_denied_unchanged(case, case.call)
                    self.assertNotIn('private', repr(result))
                with case.runs.job_lock(case.cost.job_id):
                    result = self.assert_denied_unchanged(case, case.call)
                    self.assertFalse(result.retryable)
                peer = case.root/'peer'; peer.mkdir()
                foreign = make_test_domain(peer)
                with foreign.hold(): self.assert_denied_unchanged(case, case.call)
                for store, role in ((case.runs, 'run'), (case.ledger, 'ledger'),
                                    (case.approvals, 'approval'), (case.coordinator, 'coordinator')):
                    directory, path = store.directory, store.path
                    store.directory = peer/('domain_'+role)
                    store.path = store.directory/path.name
                    try: self.assert_denied_unchanged(case, case.call)
                    finally: store.directory, store.path = directory, path
                # Caller need not pre-acquire: the public API must acquire internally.
                self.assert_success(case, case.call())
                self.assert_locks_released(case)

    def test_execution_checkpoint_rejects_foreign_store_without_review_write(self):
        for api in ('mark_execution_pending', 'mark_execution_consumed'):
            with self.subTest(api=api), self.case(api) as case:
                peer = case.root/'peer'; peer.mkdir()
                make_test_domain(peer)
                foreign = OnlineExecutionStore(peer/'domain_execution')
                with patch.object(foreign, 'get', side_effect=AssertionError('foreign read')) as read:
                    result = self.assert_denied_unchanged(case, lambda:case.call(execution_store=foreign))
                    self.assertEqual(result.code, 'ONLINE_COST_EXECUTION_DOMAIN_INVALID')
                    manifest = peer/'.online-execution-domain.json'
                    manifest.rename(peer/'removed_manifest')
                    self.assert_denied_unchanged(case, lambda:case.call(execution_store=foreign))
                read.assert_not_called()
                self.assert_success(case, case.call())

    def test_execution_checkpoint_rejects_retargeted_path_without_review_write(self):
        for api in ('mark_execution_pending', 'mark_execution_consumed'):
            with self.subTest(api=api), self.case(api) as case:
                original = case.executions.path
                case.executions.path = case.executions.directory/'other.sqlite3'
                try: self.assert_denied_unchanged(case, case.call)
                finally: case.executions.path = original
                self.assert_success(case, case.call())

    def test_every_public_writer_same_thread_outer_reentry(self):
        for api in APIS:
            with self.subTest(api=api), self.case(api) as case, case.barrier.hold():
                self.assert_success(case, case.call())

    def test_invalid_execution_store_type_cannot_poison_checkpoint(self):
        for api in ('mark_execution_pending', 'mark_execution_consumed'):
            with self.subTest(api=api), self.case(api) as case:
                for invalid in (None, object()):
                    self.assert_denied_unchanged(case, lambda:getattr(case.coordinator, api)(
                        case.cost, case.scope, invalid))
                self.assert_success(case, case.call())

    def test_execution_read_io_and_busy_keep_existing_recovery_meaning(self):
        for api in ('mark_execution_pending', 'mark_execution_consumed'):
            with self.subTest(api=api), self.case(api) as case:
                before = snapshot(case.root)
                with patch.object(case.executions, 'get', side_effect=ExecutionStoreError('EXECUTION_STORE_IO_OR_DATA_ERROR')):
                    result = case.call()
                self.assertEqual(result.status, 'recovery_required')
                self.assertFalse(result.manual_review_persisted)
                self.assertEqual(snapshot(case.root), before)
                with patch.object(case.executions, 'get', side_effect=ExecutionStoreBusy('EXECUTION_STORE_BUSY')):
                    self.assert_denied_unchanged(case, case.call, busy=True)
                self.assert_success(case, case.call())

    def test_two_threads_have_one_writer_for_each_public_api(self):
        for api in APIS:
            with self.subTest(api=api), self.case(api) as case:
                entered, release = threading.Event(), threading.Event()
                results = []
                original = case.coordinator._save
                def save(document):
                    if not entered.is_set():
                        entered.set()
                        if not release.wait(15): raise RuntimeError('bounded writer gate timeout')
                    return original(document)
                def owner(): results.append(case.call())
                with patch.object(case.coordinator, '_save', side_effect=save):
                    thread = threading.Thread(target=owner); thread.start()
                    try:
                        self.assertTrue(entered.wait(15))
                        # Owner may already have committed Ledger.reserve during
                        # recovery. The contender must not alter this paused state.
                        before = snapshot(case.root)
                        self.assert_denied_unchanged(case, case.call, busy=True)
                        self.assertEqual(snapshot(case.root), before)
                    finally: release.set(); thread.join(20)
                self.assertFalse(thread.is_alive())
                self.assertEqual(len(results), 1)
                self.assert_success(case, results[0])
                self.assert_locks_released(case)

    def test_separate_process_contends_at_each_public_api(self):
        context = multiprocessing.get_context('spawn')
        for api in APIS:
            with self.subTest(api=api), self.case(api) as case:
                ready, go = context.Event(), context.Event()
                queue = context.Queue()
                process = context.Process(target=child_writer, args=(str(case.root), api, ready, go, queue))
                entered, release = threading.Event(), threading.Event()
                results = []
                original = case.coordinator._save
                def save(document):
                    if not entered.is_set():
                        entered.set()
                        if not release.wait(25): raise RuntimeError('bounded process gate timeout')
                    return original(document)
                process.start()
                thread = None
                try:
                    self.assertTrue(ready.wait(20))
                    with patch.object(case.coordinator, '_save', side_effect=save):
                        thread = threading.Thread(target=lambda:results.append(case.call())); thread.start()
                        try:
                            self.assertTrue(entered.wait(15))
                            before = snapshot(case.root)
                            go.set()
                            self.assertEqual(queue.get(timeout=20), ('blocked', True, True, False, False))
                            self.assertEqual(snapshot(case.root), before)
                        finally: release.set(); thread.join(20)
                    self.assertFalse(thread.is_alive())
                    process.join(10); self.assertEqual(process.exitcode, 0)
                    self.assert_success(case, results[0])
                    self.assert_locks_released(case)
                finally:
                    release.set(); go.set()
                    if thread is not None: thread.join(20)
                    if process.is_alive(): process.terminate(); process.join(5)
                    queue.close()

    def test_exception_before_save_releases_locks_for_every_writer(self):
        for api in APIS:
            with self.subTest(api=api), self.case(api) as case:
                before = snapshot(case.root)
                with patch.object(case.coordinator, '_save', side_effect=OSError('synthetic disk failure')):
                    result = case.call()
                self.assertFalse(result.executed); self.assertFalse(result.submission_allowed)
                self.assertEqual(result.status, 'manual_review_required' if api == 'review_execution'
                                 else 'recovery_required')
                if api == 'recover':
                    # Recovery may commit Ledger.reserve BEFORE its next Coordinator
                    # save. Preserve that partial success; never assert cross-store atomicity.
                    self.assertEqual((case.ledger.get(case.cost.job_id).state,
                                      case.ledger.get(case.cost.job_id).revision), ('reserved', 1))
                    self.assertEqual(case.ledger.balance().reserved, '2')
                    self.assertEqual(case.coordinator.get(case.cost.job_id).phase, 'reservation_pending')
                    self.assertEqual(case.runs.get(case.cost.job_id).state, 'prepared')
                    after = snapshot(case.root)
                    ledger_path = str(case.ledger.path.relative_to(case.root))
                    self.assertEqual({k:v for k,v in after.items() if k != ledger_path},
                                     {k:v for k,v in before.items() if k != ledger_path})
                else:
                    self.assertEqual(snapshot(case.root), before)
                self.assert_locks_released(case)
                self.assert_success(case, case.call())

    def test_commit_then_response_loss_preserves_records_and_releases_locks(self):
        for api in APIS:
            with self.subTest(api=api), self.case(api) as case:
                original = case.coordinator._save
                def save(document):
                    original(document)
                    raise OSError('synthetic lost acknowledgement')
                with patch.object(case.coordinator, '_save', side_effect=save): result = case.call()
                self.assertFalse(result.executed); self.assertFalse(result.submission_allowed)
                self.assertEqual(result.status, 'manual_review_required' if api == 'review_execution'
                                 else 'recovery_required')
                self.assert_locks_released(case)
                # No automatic replay/recovery: retain and validate the committed checkpoint.
                saved = case.coordinator.get(case.cost.job_id)
                expected = {'coordinate':('bound',1), 'coordinate_execution':('bound',1),
                    'recover':('reserved',3), 'settle_local':('settlement_pending',8),
                    'mark_execution_pending':('execution_consumption_pending',8),
                    'mark_execution_consumed':('execution_consumed',9),
                    'review_execution':('manual_review_required',8)}
                self.assertEqual((saved.phase, saved.revision), expected[api])
                before = snapshot(case.root)
                self.assertEqual(case.coordinator.get(case.cost.job_id), saved)
                self.assertEqual(snapshot(case.root), before)

    def test_low_level_paths_cannot_write_without_barrier(self):
        with self.case('coordinate_execution') as case:
            document = case.coordinator._load()
            before = snapshot(case.root)
            with self.assertRaises(ValueError): case.coordinator._save(document)
            with self.assertRaises(ValueError):
                case.coordinator._append(document, case.cost, 'bound')
            reviewed = case.coordinator._review(case.cost, 'SYNTHETIC_REVIEW')
            self.assertFalse(reviewed.manual_review_persisted)
            self.assertEqual(snapshot(case.root), before)

    def test_submit_is_permanently_blocked_without_writes(self):
        with self.case('coordinate_execution') as case:
            before = snapshot(case.root)
            with patch('socket.socket', side_effect=AssertionError('network')), \
                 patch('subprocess.Popen', side_effect=AssertionError('process')):
                result = case.coordinator.submit()
            self.assertEqual(result.code, 'ONLINE_COST_EXTERNAL_SUBMISSION_DISABLED')
            self.assertFalse(result.executed); self.assertFalse(result.submission_allowed)
            self.assertEqual(snapshot(case.root), before)


if __name__ == '__main__': unittest.main()
