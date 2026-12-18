"""Local cost accounting only: no executor, transport or real charges."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from decimal import Decimal, localcontext
import importlib
import json
import multiprocessing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


def reserve_in_process(directory, queue):
    from app.flow.cost_ledger import CostLedger, LedgerBusy, LimitExceeded
    try:
        ledger = CostLedger(Path(directory), currency='TEST_CREDIT', total_limit='10')
        record = ledger.reserve('process_job', amount='6', max_cost='6', reason='test')
        queue.put(record.state)
    except (LedgerBusy, LimitExceeded) as error:
        queue.put(type(error).__name__)


def race_reserve(directory, job_id, start, queue):
    from app.flow.cost_ledger import CostLedger, LedgerBusy, LimitExceeded
    start.wait(15)
    try:
        ledger = CostLedger(Path(directory), currency='TEST_CREDIT', total_limit='10')
        queue.put(ledger.reserve(job_id, amount='6', max_cost='6', reason='test').state)
    except (LedgerBusy, LimitExceeded) as error:
        queue.put(type(error).__name__)


def hold_lock(directory, queue):
    from app.flow.state_store import file_lock
    import time
    root = Path(directory)
    with file_lock(root/'cost_ledger.lock', root=root):
        queue.put('locked')
        time.sleep(30)


class CostLedgerTests(unittest.TestCase):
    def setUp(self):
        self.mod = importlib.import_module('app.flow.cost_ledger')
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        from test_online_execution_barrier import make_test_domain
        self.root = Path(self.temp.name).resolve()/'ledger'
        make_test_domain(self.root.parent,ledger=self.root)
        self.now = datetime(2026, 12, 10, tzinfo=timezone.utc)
        self.ledger = self.mod.CostLedger(self.root, currency='TEST_CREDIT', total_limit='10',
            clock=lambda:self.now, create=True)

    def reserve(self, job='job', amount='6', cap='6'):
        return self.ledger.reserve(job, amount=amount, max_cost=cap, reason='test')

    def submitted(self, job='job'):
        record = self.reserve(job)
        return self.ledger.mark_submitted(job, expected_revision=record.revision, reason='before_dispatch')

    def settle(self, job='job', amount='4', evidence='receipt_1', revision=2):
        return self.ledger.settle(job, actual_cost=amount, evidence_id=evidence,
            expected_revision=revision, reason='confirmed_charge')

    def test_missing_ledger_requires_explicit_initialization_and_never_resets_during_use(self):
        from test_online_execution_barrier import make_test_domain
        empty_domain=self.root.parent/'empty_domain'; empty_domain.mkdir()
        make_test_domain(empty_domain)
        empty=empty_domain/'domain_ledger'
        with self.assertRaises(self.mod.LedgerError):
            self.mod.CostLedger(empty, currency='USD', total_limit='10')
        self.reserve()
        self.ledger.path.unlink()
        with self.assertRaises(self.mod.LedgerError): self.reserve('other')
        with self.assertRaises(self.mod.LedgerError):
            self.mod.CostLedger(self.root, currency='TEST_CREDIT', total_limit='10')

    def test_reservation_limits_and_decimal_balance(self):
        record = self.reserve(amount='0.1', cap='0.2')
        self.assertEqual(record.reserved_amount, '0.1')
        self.reserve('second', '0.2', '0.2')
        self.assertEqual(self.ledger.balance().reserved, '0.3')
        self.assertEqual(self.ledger.balance().available, '9.7')
        with self.assertRaises(self.mod.LimitExceeded): self.reserve('too_large', '3', '2')
        with self.assertRaises(self.mod.LimitExceeded): self.reserve('too_many', '10', '10')

    def test_caller_decimal_precision_cannot_round_away_limit_excess(self):
        self.reserve(amount='6.123456', cap='6.123456')
        with localcontext() as context:
            context.prec = 2
            with self.assertRaises(self.mod.LimitExceeded):
                self.reserve('second', '3.9', '3.9')
            self.assertEqual(self.ledger.balance().available, '3.876544')

    def test_duplicate_reservation_preserves_bytes_and_timestamp(self):
        first = self.reserve()
        before = self.ledger.path.read_bytes()
        self.now += timedelta(minutes=1)
        self.assertEqual(self.reserve(), first)
        self.assertEqual(self.ledger.path.read_bytes(), before)
        with self.assertRaises(self.mod.LedgerConflict): self.reserve(amount='5')

    def test_submission_requires_existing_reservation_and_revision(self):
        with self.assertRaises(self.mod.LedgerError):
            self.ledger.mark_submitted('missing', expected_revision=1, reason='test')
        self.reserve()
        with self.assertRaises(self.mod.LedgerConflict):
            self.ledger.mark_submitted('job', expected_revision=2, reason='test')
        self.assertEqual(self.ledger.get('job').state, 'reserved')

    def test_settlement_releases_only_confirmed_difference(self):
        self.submitted()
        result = self.settle()
        self.assertEqual(result.state, 'settled')
        self.assertEqual(result.actual_cost, '4')
        balance = self.ledger.balance()
        self.assertEqual((balance.reserved, balance.spent, balance.available), ('0', '4', '6'))

    def test_uncertain_failure_keeps_reserved_cost_until_evidenced_settlement(self):
        self.submitted()
        result = self.ledger.mark_uncertain('job', expected_revision=2, reason='request_failed_charge_unknown')
        self.assertEqual(result.state, 'cost_unknown')
        self.assertEqual(self.ledger.balance().reserved, '6')
        with self.assertRaises(self.mod.LedgerConflict):
            self.ledger.release('job', expected_revision=3, reason='assumed_refund')
        self.assertEqual(self.settle(amount='0', revision=3).actual_cost, '0')
        self.assertEqual(self.ledger.balance().available, '10')

    def test_release_before_submission_is_terminal_and_cannot_reserve_again(self):
        self.reserve()
        released = self.ledger.release('job', expected_revision=1, reason='cancelled_before_submission')
        self.assertEqual(released.state, 'released')
        self.assertEqual(self.reserve(), released)
        with self.assertRaises(self.mod.LedgerConflict):
            self.ledger.mark_submitted('job', expected_revision=2, reason='again')

    def test_duplicate_settlement_reuses_receipt_and_conflicting_settlement_fails(self):
        self.submitted()
        first = self.settle()
        before = self.ledger.path.read_bytes()
        self.assertEqual(self.settle(), first)  # Original revision can recover an uncertain commit.
        self.assertEqual(before, self.ledger.path.read_bytes())
        with self.assertRaises(self.mod.LedgerConflict): self.settle(amount='5')
        with self.assertRaises(self.mod.LedgerConflict): self.settle(evidence='another_receipt')

    def test_evidence_cannot_settle_two_different_jobs(self):
        self.submitted(); self.settle(amount='1')
        self.reserve('second', '2', '2')
        self.ledger.mark_submitted('second', expected_revision=1, reason='before_dispatch')
        with self.assertRaises(self.mod.LedgerConflict): self.settle('second', amount='1')

    def test_actual_overrun_is_recorded_and_blocks_further_reservations(self):
        self.submitted()
        record = self.settle(amount='12')
        self.assertTrue(record.overrun)
        self.assertEqual(self.ledger.balance().spent, '12')
        self.assertEqual(self.ledger.balance().available, '0')
        self.assertEqual(self.ledger.balance().overrun, '2')
        with self.assertRaises(self.mod.LimitExceeded): self.reserve('other', '1', '1')

    def test_reopen_recovers_history_and_rejects_different_currency_or_budget(self):
        self.submitted()
        reopened = self.mod.CostLedger(self.root, currency='TEST_CREDIT', total_limit='10')
        self.assertEqual(reopened.get('job').state, 'submission_unknown')
        self.assertEqual(len(reopened.history('job')), 2)
        for kwargs in ({'currency':'USD','total_limit':'10'}, {'currency':'TEST_CREDIT','total_limit':'20'}):
            with self.assertRaises(self.mod.LedgerConflict): self.mod.CostLedger(self.root, **kwargs)

    def test_concurrent_reservations_never_exceed_shared_limit(self):
        def attempt(index):
            try:
                ledger = self.mod.CostLedger(self.root, currency='TEST_CREDIT', total_limit='10')
                return ledger.reserve('job_'+str(index), amount='6', max_cost='6', reason='test').state
            except (self.mod.LedgerBusy, self.mod.LimitExceeded) as error: return type(error).__name__
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(attempt, range(8)))
        self.assertEqual(results.count('reserved'), 1)
        self.assertEqual(self.ledger.balance().reserved, '6')

    def test_separate_process_observes_persisted_limit_and_recovers_after_restart(self):
        self.reserve()
        context = multiprocessing.get_context('spawn')
        queue = context.Queue()
        self.addCleanup(queue.close)
        process = context.Process(target=reserve_in_process, args=(str(self.root),queue))
        process.start(); process.join(20)
        if process.is_alive(): process.terminate(); process.join(5)
        self.assertEqual(process.exitcode, 0)
        self.assertEqual(queue.get(timeout=3), 'LimitExceeded')
        self.assertEqual(self.ledger.balance().reserved, '6')

    def test_native_lock_blocks_other_process_and_releases_for_next_process(self):
        context = multiprocessing.get_context('spawn')
        queue = context.Queue(); self.addCleanup(queue.close)
        for held, expected in ((True, 'LedgerBusy'), (False, 'reserved')):
            def execute():
                process = context.Process(target=reserve_in_process, args=(str(self.root), queue))
                process.start(); process.join(20)
                if process.is_alive(): process.terminate(); process.join(5)
                self.assertEqual(process.exitcode, 0)
                self.assertEqual(queue.get(timeout=3), expected)
            if held:
                with self.mod.file_lock(self.ledger.lock_path, root=self.root): execute()
            else:
                execute()
        self.assertEqual(self.ledger.balance().reserved, '6')

    def test_concurrent_duplicate_settlement_creates_one_event(self):
        self.submitted()
        def attempt(_):
            try: return self.settle().state
            except self.mod.LedgerBusy: return 'busy'
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(attempt, range(6)))
        self.assertIn('settled', results)
        self.assertEqual(len(self.ledger.history('job')), 3)
        self.assertEqual(self.settle().actual_cost, '4')
        self.assertEqual(self.ledger.balance().spent, '4')

    def test_fsync_failure_preserves_original_and_does_not_release_reservation(self):
        self.submitted()
        before = self.ledger.path.read_bytes()
        with patch.object(self.mod.os, 'fsync', side_effect=OSError('write failure')):
            with self.assertRaises(self.mod.LedgerError): self.settle()
        self.assertEqual(self.ledger.path.read_bytes(), before)
        self.assertEqual(self.ledger.balance().reserved, '6')
        self.assertEqual(self.settle().state, 'settled')

    def test_precommit_orphan_temporary_file_is_not_treated_as_committed_cost(self):
        self.reserve()
        orphan = self.root/'.cost-interrupted.tmp'
        orphan.write_bytes(b'{partial uncommitted data')
        reopened = self.mod.CostLedger(self.root, currency='TEST_CREDIT', total_limit='10')
        self.assertEqual(reopened.balance().reserved, '6')
        self.assertEqual(orphan.read_bytes(), b'{partial uncommitted data')

    def test_settlement_requires_submission_and_nonempty_evidence(self):
        self.reserve()
        with self.assertRaises(self.mod.LedgerConflict): self.settle(revision=1)
        self.ledger.mark_submitted('job', expected_revision=1, reason='before_dispatch')
        with self.assertRaises(self.mod.LedgerError): self.settle(evidence='')
        self.assertEqual(self.ledger.balance().reserved, '6')

    def test_reservation_keeps_capacity_for_worst_case_remaining_events(self):
        with patch.object(self.mod, '_MAX_BYTES', 16000):
            self.reserve(amount='1', cap='1')
            with self.assertRaisesRegex(self.mod.LedgerError, 'CAPACITY'):
                self.reserve('second', '1', '1')
            long_reason = '\U0010ffff'*256
            intent = self.ledger.mark_submitted('job', expected_revision=1, reason=long_reason)
            unknown = self.ledger.mark_uncertain('job', expected_revision=intent.revision, reason=long_reason)
            self.ledger.settle('job', actual_cost='999999999999.999999', evidence_id='x'*128,
                expected_revision=unknown.revision, reason=long_reason)
            self.assertEqual(self.ledger.get('job').state, 'settled')
            self.assertLess(self.ledger.path.stat().st_size, 16000)

    def test_simultaneous_process_reservations_cannot_overspend(self):
        context = multiprocessing.get_context('spawn')
        queue, start = context.Queue(), context.Event()
        self.addCleanup(queue.close)
        processes = [context.Process(target=race_reserve, args=(str(self.root),'worker_'+str(i),start,queue))
                     for i in range(3)]
        try:
            for process in processes: process.start()
            start.set()
            for process in processes: process.join(20)
            self.assertTrue(all(process.exitcode == 0 for process in processes))
            results = [queue.get(timeout=3) for _ in processes]
            self.assertEqual(results.count('reserved'), 1)
            self.assertEqual(self.ledger.balance().reserved, '6')
        finally:
            for process in processes:
                if process.is_alive(): process.terminate(); process.join(5)

    def test_killed_test_lock_owner_does_not_reset_costs_or_leave_lock_held(self):
        self.reserve()
        context = multiprocessing.get_context('spawn')
        queue = context.Queue(); self.addCleanup(queue.close)
        process = context.Process(target=hold_lock, args=(str(self.root),queue))
        try:
            process.start()
            self.assertEqual(queue.get(timeout=15), 'locked')
            with self.assertRaises(self.mod.LedgerBusy): self.ledger.get('job')
        finally:
            if process.is_alive(): process.terminate()
            process.join(5)
        reopened = self.mod.CostLedger(self.root, currency='TEST_CREDIT', total_limit='10')
        self.assertEqual(reopened.get('job').state, 'reserved')
        self.assertEqual(reopened.reserve('second', amount='4', max_cost='4', reason='test').state, 'reserved')

    def test_symlink_root_is_rejected(self):
        import os
        alias = self.root/'linked'
        try: os.symlink(self.root, alias, target_is_directory=True)
        except OSError as error: self.skipTest('symlink unavailable: '+type(error).__name__)
        with self.assertRaises(self.mod.LedgerError):
            self.mod.CostLedger(alias, currency='TEST_CREDIT', total_limit='10')

    def test_busy_is_distinct_from_io_failure(self):
        with self.mod.file_lock(self.ledger.lock_path, root=self.root):
            with self.assertRaises(self.mod.LedgerBusy): self.reserve()
        with patch.object(Path, 'open', side_effect=PermissionError('private detail')):
            with self.assertRaises(self.mod.LedgerError) as caught: self.reserve()
        self.assertNotIsInstance(caught.exception, self.mod.LedgerBusy)
        self.assertNotIn('private detail', str(caught.exception))

    def test_save_failure_before_commit_preserves_previous_record_and_allows_retry(self):
        first = self.reserve()
        original = self.ledger.path.read_bytes()
        with patch.object(self.mod.os, 'replace', side_effect=OSError('disk error')):
            with self.assertRaises(self.mod.LedgerError):
                self.ledger.mark_submitted('job', expected_revision=1, reason='before_dispatch')
        self.assertEqual(self.ledger.get('job'), first)
        self.assertEqual(self.ledger.path.read_bytes(), original)
        self.assertFalse(list(self.root.glob('*.tmp')))
        self.assertEqual(self.ledger.mark_submitted('job', expected_revision=1, reason='before_dispatch').state,
                         'submission_unknown')

    def test_failure_after_replace_is_recovered_without_double_settlement(self):
        self.submitted()
        replace = self.mod.os.replace
        def commit_then_error(source, destination):
            replace(source, destination)
            raise OSError('lost commit acknowledgement')
        with patch.object(self.mod.os, 'replace', side_effect=commit_then_error):
            with self.assertRaises(self.mod.LedgerError): self.settle()
        self.assertEqual(self.settle().state, 'settled')
        self.assertEqual(len(self.ledger.history('job')), 3)
        self.assertEqual(self.ledger.balance().spent, '4')

    def test_corruption_and_unknown_fields_versions_fail_closed(self):
        self.reserve()
        raw = self.ledger.path.read_bytes()
        document = json.loads(raw)
        document['events'][0]['record']['reserved_amount'] = '1'
        self.ledger.path.write_text(json.dumps(document), encoding='utf-8')
        with self.assertRaises(self.mod.LedgerError): self.ledger.balance()
        self.ledger.path.write_bytes(raw)
        for change in ({'schema_version':2}, {'extra':True}):
            document = json.loads(raw); document.update(change)
            self.ledger.path.write_text(json.dumps(document), encoding='utf-8')
            with self.assertRaises(self.mod.LedgerError): self.ledger.get('job')

    def test_invalid_amount_types_precision_and_nonfinite_values_rejected(self):
        for amount in (True, 1, 0.1, Decimal('1'), 'NaN', 'Infinity', '-1', '1e2', '0', '01', '0.0000001'):
            with self.subTest(amount=amount), self.assertRaises(self.mod.LedgerError):
                self.reserve(amount=amount)

    def test_clock_failure_and_backwards_clock_do_not_modify_ledger(self):
        self.reserve()
        before = self.ledger.path.read_bytes()
        self.now -= timedelta(seconds=1)
        with self.assertRaises(self.mod.LedgerError):
            self.ledger.mark_submitted('job', expected_revision=1, reason='test')
        self.assertEqual(before, self.ledger.path.read_bytes())

    def test_paths_and_hardlinks_are_rejected(self):
        with self.assertRaises(self.mod.LedgerError):
            self.mod.CostLedger(Path('relative'), currency='USD', total_limit='10')
        self.reserve()
        import os
        alias = self.root/'alias.json'
        os.link(self.ledger.path, alias)
        with self.assertRaises(self.mod.LedgerError): self.ledger.get('job')

    def test_no_browser_or_network_side_effects_and_generation_stays_blocked(self):
        import socket, subprocess
        from app.flow.online_approval import OnlineApproval
        from app.flow.online_policy import OnlinePolicy, OnlinePolicyDenied
        with patch.object(socket, 'socket', side_effect=AssertionError('network')), \
             patch.object(subprocess, 'Popen', side_effect=AssertionError('process')):
            self.submitted(); self.settle()
        approval = OnlineApproval('approval', 'flow', 'project', 'a'*64, 'session', 1,
            '2026-12-01T00:00:00+00:00', '2027-01-01T00:00:00+00:00', generation=True)
        with self.assertRaisesRegex(OnlinePolicyDenied, 'ONLINE_COST_CONTROL_REQUIRED'):
            OnlinePolicy().require(approval, 'generation', service='flow', project_id='project',
                task_key='a'*64, session_id='session', revision=1, now=self.now)


if __name__ == '__main__':
    unittest.main()
