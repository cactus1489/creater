"""Synthetic local writer boundaries; no services, Sandbox or user data."""
from contextlib import closing
import json
import sqlite3
import threading
import unittest
from unittest.mock import patch

import test_online_cost_coordinator as coordinator_fixture
from test_online_execution_store import contract
from app.flow.online_execution_barrier import OnlineExecutionBarrier
from app.flow.online_execution_store import OnlineExecutionStore, ExecutionStoreError


class OnlineWriterBoundaryTests(unittest.TestCase):
    def setUp(self):
        case=coordinator_fixture.CoordinatorTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.case=case
        self.barrier=OnlineExecutionBarrier(case.root)
        self.execution=OnlineExecutionStore(case.root/'domain_execution')
        self.execution.initialize()

    def test_read_connection_cannot_publish_sql_updates(self):
        for sql in ("UPDATE store_metadata SET store_id='"+'f'*32+"'",
                    "PRAGMA query_only=OFF", "ATTACH DATABASE ':memory:' AS other"):
            before=self.execution.path.read_bytes()
            with self.subTest(sql=sql),self.assertRaises(ExecutionStoreError):
                with self.execution._connection() as db: db.execute(sql)
            self.assertEqual(self.execution.path.read_bytes(),before)
            self.assertTrue(self.execution.verify_integrity().ok)

    def test_unowned_low_level_write_connection_is_rejected_before_open(self):
        original=sqlite3.connect
        with patch('app.flow.online_execution_store.sqlite3.connect',wraps=original) as connect:
            with self.assertRaises(ExecutionStoreError):
                with self.execution._connection_locked(write=True): self.fail('unowned writer admitted')
            connect.assert_not_called()

    def test_event_helper_requires_writer_ownership(self):
        before=self.execution.path.read_bytes()
        with closing(sqlite3.connect(self.execution.path,isolation_level=None)) as db:
            with self.assertRaises(ExecutionStoreError):
                self.execution._append_event(db,'unowned',contract().events[0],'')
        self.assertEqual(self.execution.path.read_bytes(),before)
        self.assertTrue(self.execution.verify_integrity().ok)

    def test_journal_recovery_cannot_write_while_another_owner_holds_barrier(self):
        from app.flow.online_execution_store import ExecutionStoreBusy
        journal=self.execution.directory/'executions.sqlite3-journal'
        journal.write_bytes(b'')
        ready,finish=threading.Event(),threading.Event()
        errors=[]
        def owner():
            try:
                with self.barrier.hold():
                    ready.set()
                    if not finish.wait(10): raise RuntimeError('test timeout')
            except Exception as error: errors.append(error); ready.set()
        thread=threading.Thread(target=owner)
        thread.start()
        try:
            self.assertTrue(ready.wait(5))
            self.assertEqual(errors,[])
            with self.assertRaises(ExecutionStoreBusy): self.execution.verify_integrity()
        finally:
            finish.set(); thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors,[])
        self.assertTrue(self.execution.verify_integrity().ok)

    def rollback_cases(self):
        c=self.case
        def coordinate():
            result=c.coordinator.coordinate(c.binding)
            self.assertEqual(result.status,'intent_recorded',result)
        yield 'coordinator',c.coordinator,c.coordinator._save,coordinate
        yield 'approval',c.approvals,c.approvals._write,lambda:c.approvals.revoke('approval',expected_revision=1)
        yield 'run',c.runs,c.runs._write,lambda:c.runs.transition('job','submitted_confirmed',expected_record_revision=2)
        c.ledger.reserve('rollback_job',amount='1',max_cost='1',reason='test')
        yield 'ledger',c.ledger,c.ledger._write,lambda:c.ledger.mark_submitted('rollback_job',expected_revision=1,reason='test')

    def test_old_valid_json_cannot_replace_new_history_even_with_barrier(self):
        for role,store,publish,advance in self.rollback_cases():
            with self.subTest(role=role):
                stale=json.loads(store.path.read_text())
                original=store.path.read_bytes()
                advance()
                current=store.path.read_bytes()
                self.assertNotEqual(current,original)
                with self.barrier.hold(),self.assertRaises(ValueError): publish(stale)
                self.assertEqual(store.path.read_bytes(),current)

    def test_missing_barrier_cannot_publish_even_an_identical_document(self):
        for store,publish in ((self.case.approvals,self.case.approvals._write),
                              (self.case.runs,self.case.runs._write),
                              (self.case.ledger,self.case.ledger._write),
                              (self.case.coordinator,self.case.coordinator._save)):
            with self.subTest(store=type(store).__name__):
                before=store.path.read_bytes()
                with self.assertRaises(ValueError): publish(json.loads(before))
                self.assertEqual(store.path.read_bytes(),before)

    def test_foreign_domain_cannot_publish(self):
        import tempfile
        from pathlib import Path
        from test_online_execution_barrier import make_test_domain
        with tempfile.TemporaryDirectory() as directory:
            foreign=make_test_domain(Path(directory))
            before=self.case.runs.path.read_bytes()
            with foreign.hold(),self.assertRaises(ValueError):
                self.case.runs._write(json.loads(before))
            self.assertEqual(self.case.runs.path.read_bytes(),before)

    def test_generic_legacy_json_api_cannot_target_online_state(self):
        import app.flow.state_store as legacy
        for store in (self.case.approvals,self.case.runs,self.case.ledger,self.case.coordinator):
            before=store.path.read_bytes()
            with self.subTest(store=type(store).__name__),patch.object(legacy,'JOBS_ROOT',self.case.root):
                with self.assertRaises(ValueError): legacy.atomic_json(store.path,json.loads(before))
                with self.assertRaises(ValueError): legacy.JSONLedger(store.path,{}).update(lambda data:data.clear())
            self.assertEqual(store.path.read_bytes(),before)

    def test_generic_legacy_api_keeps_fake_files_writable(self):
        import app.flow.state_store as legacy
        path=self.case.root/'fake_backend.json'
        with patch.object(legacy,'JOBS_ROOT',self.case.root):
            ledger=legacy.JSONLedger(path,{'schema_version':1,'jobs':{}})
            ledger.update(lambda data:data['jobs'].update(synthetic=True))
            self.assertEqual(ledger.read()['jobs'],{'synthetic':True})

    def test_same_revision_rewrite_and_job_removal_are_rejected(self):
        current=self.case.approvals.path.read_bytes()
        for mutate in (lambda data:data['records'].clear(),
                       lambda data:data['records']['approval'][0]['approval'].update(browser=False)):
            data=json.loads(current); mutate(data)
            with self.subTest(data=data),self.barrier.hold(),self.assertRaises(ValueError):
                self.case.approvals._write(data)
            self.assertEqual(self.case.approvals.path.read_bytes(),current)

    def test_normal_writers_consume_and_restart_without_a_new_attempt(self):
        item=contract()
        self.assertTrue(self.execution.register(item).changed)
        result=self.execution.consume_attempt('logical_1',expected_revision=3,
            scope=item.binding,submission_attempt_id='attempt_1')
        self.assertTrue(result.changed)
        self.assertFalse(result.submission_allowed)
        restarted=OnlineExecutionStore(self.execution.directory)
        self.assertTrue(restarted.get('logical_1').attempt_consumed)
        with self.assertRaises(ExecutionStoreError):
            restarted.consume_attempt('logical_1',expected_revision=4,
                scope=item.binding,submission_attempt_id='attempt_2')

    def test_external_same_account_sqlite_is_not_claimed_as_blocked(self):
        # Honest trust-boundary evidence: our connection policy cannot affect a
        # different sqlite3.connect() opened by the same filesystem principal.
        with self.barrier.hold(),closing(sqlite3.connect(self.execution.path)) as db:
            with db: db.execute('UPDATE store_metadata SET store_id=?',('a'*32,))
        with closing(sqlite3.connect(self.execution.path)) as db:
            self.assertEqual(db.execute('SELECT store_id FROM store_metadata').fetchone(),('a'*32,))
        self.assertTrue(self.execution.verify_integrity().ok)


if __name__=='__main__': unittest.main()
