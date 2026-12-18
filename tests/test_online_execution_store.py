"""Isolated SQLite persistence tests; never execute an external operation."""
from dataclasses import replace
from contextlib import closing
import multiprocessing
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from app.flow.online_execution_contract import ExecutionBinding, OnlineExecutionContract


def contract(**changes):
    binding = ExecutionBinding('logical_1', 'online_1', 'online_plan_'+'a'*64,
        'approval_1', 1, 'reservation_1', 'b'*64, 'attempt_1', '2', '2', 'USD', 'USD')
    binding = replace(binding, **changes)
    item = OnlineExecutionContract.prepare(binding, ledger_revision=1)
    for state in ('reserved', 'submission_intent'):
        item = item.transition(state, expected_revision=item.revision, scope=binding)
    return item


def consume_worker(directory, gate, queue):
    from app.flow.online_execution_store import OnlineExecutionStore, ExecutionStoreError
    gate.wait(15)
    try:
        result = OnlineExecutionStore(Path(directory)).consume_attempt('logical_1',
            expected_revision=3, scope=contract().binding, submission_attempt_id='attempt_1')
        queue.put(('result', result.changed, result.executed, result.submission_allowed))
    except ExecutionStoreError as error:
        queue.put(('error', str(error)))


class ExecutionStoreTests(unittest.TestCase):
    def setUp(self):
        from app.flow.online_execution_store import OnlineExecutionStore
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        from test_online_execution_barrier import make_test_domain
        self.directory = Path(self.temp.name).resolve()/'execution'
        make_test_domain(self.directory.parent,execution=self.directory)
        self.store = OnlineExecutionStore(self.directory)
        self.store.initialize()

    def register(self):
        return self.store.register(contract())

    def consume(self, **changes):
        arguments = dict(expected_revision=3, scope=contract().binding,
                         submission_attempt_id='attempt_1')
        arguments.update(changes)
        return self.store.consume_attempt('logical_1', **arguments)

    def test_register_and_exact_duplicate(self):
        self.assertTrue(self.register().changed)
        self.assertFalse(self.register().changed)
        saved = self.store.get('logical_1')
        self.assertTrue(saved.recovery_required)
        self.assertEqual(saved.state.value, 'submission_intent')
        self.assertEqual(len(self.store.history('logical_1')), 3)
        self.assertFalse(self.register().submission_allowed)

    def test_unique_identities(self):
        from app.flow.online_execution_store import ExecutionStoreConflict
        self.register()
        for changes in ({'submission_attempt_id':'attempt_2'},
                        {'logical_job_id':'logical_2'},
                        {'logical_job_id':'logical_2','online_job_id':'online_2'},
                        {'online_job_id':'online_2','submission_attempt_id':'attempt_2'}):
            with self.subTest(changes=changes), self.assertRaises(ExecutionStoreConflict):
                self.store.register(contract(**changes))

    def test_consume_and_restart_no_new_permission(self):
        self.register()
        result = self.consume()
        self.assertTrue(result.changed)
        self.assertFalse(result.executed)
        self.assertFalse(result.submission_allowed)
        from app.flow.online_execution_store import OnlineExecutionStore, ExecutionStoreConflict
        restarted = OnlineExecutionStore(self.directory)
        self.assertTrue(restarted.get('logical_1').attempt_consumed)
        self.assertTrue(restarted.verify_integrity().ok)
        with self.assertRaises(ExecutionStoreConflict):
            self.consume(expected_revision=4)
        self.assertEqual(len(restarted.history('logical_1')), 4)

    def test_stale_and_binding_changes_leave_unconsumed(self):
        from app.flow.online_execution_store import ExecutionStoreConflict
        self.register()
        for args in ({'expected_revision':2}, {'expected_revision':True},
                     {'submission_attempt_id':'another'},
                     {'scope':replace(contract().binding, approval_revision=2)},
                     {'scope':replace(contract().binding, generation_spec_hash='c'*64)}):
            with self.subTest(args=args), self.assertRaises(ExecutionStoreConflict):
                self.consume(**args)
        self.assertFalse(self.store.get('logical_1').attempt_consumed)

    def test_imported_json_and_consumed_registration_rejected(self):
        from app.flow.online_execution_store import ExecutionStoreError
        for item in (OnlineExecutionContract.from_json(contract().to_json()),
                     contract().consume_attempt(expected_revision=3, scope=contract().binding,
                                                submission_attempt_id='attempt_1')):
            with self.assertRaises(ExecutionStoreError): self.store.register(item)

    def test_prepared_is_not_consumable(self):
        from app.flow.online_execution_store import ExecutionStoreConflict
        self.store.register(OnlineExecutionContract.prepare(contract().binding, ledger_revision=1))
        with self.assertRaises(ExecutionStoreConflict): self.consume(expected_revision=1)

    def test_multi_process_single_winner(self):
        self.register()
        context = multiprocessing.get_context('spawn')
        gate, queue = context.Event(), context.Queue()
        processes = [context.Process(target=consume_worker, args=(str(self.directory),gate,queue)) for _ in range(4)]
        try:
            for process in processes: process.start()
            gate.set()
            results = [queue.get(timeout=30) for _ in processes]
            for process in processes:
                process.join(30)
                self.assertEqual(process.exitcode, 0)
            self.assertEqual(sum(row[0]=='result' and row[1] for row in results), 1, results)
            self.assertTrue(self.store.get('logical_1').attempt_consumed)
            self.assertEqual(len(self.store.history('logical_1')),4)
        finally:
            for process in processes:
                if process.is_alive(): process.terminate()
                process.join()
            queue.close()

    def test_event_insertion_failure_rolls_back_everything(self):
        from app.flow.online_execution_store import ExecutionStoreError
        self.register()
        original = self.store._append_event
        def fail(*args):
            original(*args)
            raise OSError('injected disk failure')
        with patch.object(self.store, '_append_event', side_effect=fail):
            with self.assertRaises(ExecutionStoreError): self.consume()
        self.assertFalse(self.store.get('logical_1').attempt_consumed)
        self.assertEqual(len(self.store.history('logical_1')),3)
        self.assertTrue(self.consume().changed)

    def test_snapshot_event_and_consumption_corruption(self):
        from app.flow.online_execution_store import ExecutionStoreError
        self.register()
        with closing(sqlite3.connect(self.store.path, isolation_level=None)) as db:
            db.execute('DELETE FROM execution_events WHERE revision=2')
        with self.assertRaises(ExecutionStoreError): self.store.get('logical_1')

    def test_consumption_record_missing_is_corrupt(self):
        from app.flow.online_execution_store import ExecutionStoreError
        self.register(); self.consume()
        with closing(sqlite3.connect(self.store.path, isolation_level=None)) as db: db.execute('DELETE FROM attempt_consumptions')
        with self.assertRaises(ExecutionStoreError): self.store.verify_integrity()

    def test_snapshot_disagreement_rejected(self):
        from app.flow.online_execution_store import ExecutionStoreError
        self.register()
        with closing(sqlite3.connect(self.store.path, isolation_level=None)) as db:
            db.execute("UPDATE executions SET state='prepared'")
        with self.assertRaises(ExecutionStoreError): self.consume()

    def test_schema_and_version_changes_rejected(self):
        from app.flow.online_execution_store import ExecutionStoreError
        with closing(sqlite3.connect(self.store.path, isolation_level=None)) as db:
            db.execute('CREATE INDEX unauthorized_index ON executions(state)')
        with self.assertRaises(ExecutionStoreError): self.store.verify_integrity()

    def test_failed_conditional_update_rolls_back(self):
        from app.flow.online_execution_store import ExecutionStoreConflict
        self.register()
        original = sqlite3.connect
        class NoUpdate:
            def __init__(self, connection): self.connection=connection
            def __getattr__(self,name): return getattr(self.connection,name)
            def execute(self, sql, *args):
                if sql.startswith('UPDATE executions'):
                    return self.connection.execute('UPDATE executions SET revision=revision WHERE 0')
                return self.connection.execute(sql,*args)
        with patch('app.flow.online_execution_store.sqlite3.connect',
                   side_effect=lambda *a,**k:NoUpdate(original(*a,**k))):
            with self.assertRaises(ExecutionStoreConflict): self.consume()
        self.assertFalse(self.store.get('logical_1').attempt_consumed)
        self.assertEqual(len(self.store.history('logical_1')),3)

    def test_commit_failure_and_lost_ack_reconcile_without_resubmit(self):
        from app.flow.online_execution_store import ExecutionStoreError, ExecutionStoreConflict
        self.register()
        original = sqlite3.connect
        class FailingCommit:
            def __init__(self,connection,commit_first): self.connection,self.commit_first=connection,commit_first
            def __getattr__(self,name): return getattr(self.connection,name)
            def commit(self):
                if self.commit_first: self.connection.commit()
                raise sqlite3.OperationalError('injected I/O error')
        for commit_first in (False,True):
            with self.subTest(commit_first=commit_first):
                with patch('app.flow.online_execution_store.sqlite3.connect',
                           side_effect=lambda *a,**k:FailingCommit(original(*a,**k),commit_first)):
                    with self.assertRaises(ExecutionStoreError): self.consume()
                self.assertEqual(self.store.get('logical_1').attempt_consumed,commit_first)
        with self.assertRaises(ExecutionStoreConflict): self.consume()

    def test_disk_full_error_rolls_back(self):
        from app.flow.online_execution_store import ExecutionStoreError, ExecutionStoreBusy
        self.register()
        error=sqlite3.OperationalError('database or disk is full')
        error.sqlite_errorcode=sqlite3.SQLITE_FULL
        with patch.object(self.store,'_append_event',side_effect=error):
            with self.assertRaises(ExecutionStoreError) as caught: self.consume()
            self.assertNotIsInstance(caught.exception,ExecutionStoreBusy)
        self.assertFalse(self.store.get('logical_1').attempt_consumed)
        self.assertTrue(self.consume().changed)

    def test_rollback_failure_still_closes_handle_and_hides_details(self):
        from app.flow.online_execution_store import ExecutionStoreError
        self.register()
        original=sqlite3.connect
        opened=[]
        class BadRollback:
            def __init__(self,connection): self.connection,self.closed=connection,False
            def __getattr__(self,name): return getattr(self.connection,name)
            def rollback(self): raise sqlite3.OperationalError('secret filesystem path')
            def close(self):
                self.connection.close()
                self.closed=True
        def connect(*args,**kwargs):
            proxy=BadRollback(original(*args,**kwargs)); opened.append(proxy); return proxy
        with patch('app.flow.online_execution_store.sqlite3.connect',side_effect=connect), \
             patch.object(self.store,'_append_event',side_effect=OSError('disk failure')):
            with self.assertRaises(ExecutionStoreError) as caught: self.consume()
        self.assertNotIn('secret',str(caught.exception))
        self.assertTrue(all(item.closed for item in opened))
        self.assertFalse(self.store.get('logical_1').attempt_consumed)

    def test_directory_symlink_sidecar_rejected(self):
        from app.flow.online_execution_store import ExecutionStoreError
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/'target'
            target.write_bytes(b'not a journal')
            try: (self.directory/'executions.sqlite3-journal').symlink_to(target)
            except OSError as error: self.skipTest('OS does not permit symlinks: '+str(error.errno))
            with self.assertRaises(ExecutionStoreError): self.store.verify_integrity()

    def test_unexpected_file_and_hardlinked_sidecar_rejected(self):
        from app.flow.online_execution_store import ExecutionStoreError
        with tempfile.TemporaryDirectory() as folder:
            target=Path(folder)/'target'
            target.write_bytes(b'not a journal')
            os.link(target,self.directory/'executions.sqlite3-journal')
            with self.assertRaises(ExecutionStoreError): self.store.verify_integrity()
            (self.directory/'executions.sqlite3-journal').unlink()
        (self.directory/'unexpected').write_bytes(b'content')
        with self.assertRaises(ExecutionStoreError): self.store.verify_integrity()

    def test_no_raw_sql_or_uri_input(self):
        from app.flow.online_execution_store import ExecutionStoreError
        self.register()
        for value in ("logical_1' OR 1=1 --",'file:executions.sqlite3?mode=rwc'):
            with self.assertRaises(ExecutionStoreError): self.store.get(value)
        self.assertFalse(self.store.get('logical_1').attempt_consumed)

    def test_missing_and_corrupt_database_not_recreated(self):
        from app.flow.online_execution_store import OnlineExecutionStore, ExecutionStoreError
        with tempfile.TemporaryDirectory() as folder:
            from test_online_execution_barrier import make_test_domain
            directory=Path(folder).resolve()/'execution'
            make_test_domain(directory.parent,execution=directory)
            store = OnlineExecutionStore(directory)
            with self.assertRaises(ExecutionStoreError): store.verify_integrity()
            self.assertFalse(store.path.exists())
            store.path.write_bytes(b'not a SQLite database')
            with self.assertRaises(ExecutionStoreError): store.initialize()
            self.assertEqual(store.path.read_bytes(), b'not a SQLite database')

    def test_initialization_does_not_reset_existing(self):
        self.register(); self.consume(); self.store.initialize()
        self.assertTrue(self.store.get('logical_1').attempt_consumed)

    def test_path_rejection(self):
        from app.flow.online_execution_store import OnlineExecutionStore, ExecutionStoreError
        for value in ('relative', 'file:bad.db', r'\\server\share', self.directory/'..'/'escape'):
            with self.subTest(value=value), self.assertRaises(ExecutionStoreError): OnlineExecutionStore(value)

    def test_hardlinked_database_rejected(self):
        from app.flow.online_execution_store import ExecutionStoreError
        link = self.directory/'alias'
        os.link(self.store.path, link)
        with self.assertRaises(ExecutionStoreError): self.store.verify_integrity()
        link.unlink()

    def test_symlink_directory_rejected(self):
        from app.flow.online_execution_store import OnlineExecutionStore, ExecutionStoreError
        with tempfile.TemporaryDirectory() as folder:
            link = Path(folder)/'link'
            try: link.symlink_to(self.directory, target_is_directory=True)
            except OSError as error: self.skipTest('OS does not permit directory symlinks: '+str(error.errno))
            with self.assertRaises(ExecutionStoreError): OnlineExecutionStore(link)

    def test_busy_distinguished_from_io_error(self):
        from app.flow.online_execution_store import ExecutionStoreBusy, ExecutionStoreError
        self.register()
        with closing(sqlite3.connect(self.store.path, isolation_level=None)) as db:
            db.execute('BEGIN IMMEDIATE')
            with self.assertRaises(ExecutionStoreBusy): self.consume()
            db.rollback()
        with patch('app.flow.online_execution_store.sqlite3.connect', side_effect=PermissionError('private path')):
            with self.assertRaises(ExecutionStoreError) as caught: self.consume()
            self.assertNotIsInstance(caught.exception, ExecutionStoreBusy)
            self.assertNotIn('private path',str(caught.exception))

    def test_settings_and_money_storage(self):
        self.register()
        result = self.store.verify_integrity()
        self.assertEqual(result.journal_mode,'delete')
        self.assertEqual(result.synchronous,3)
        self.assertFalse(result.executed)
        self.assertFalse(result.submission_allowed)
        with closing(sqlite3.connect(self.store.path)) as db:
            self.assertEqual(db.execute('SELECT reservation_amount,typeof(reservation_amount) FROM executions').fetchone(), ('2','text'))


if __name__ == '__main__': unittest.main()
