import concurrent.futures
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from dataclasses import replace
from unittest.mock import patch
from app.flow.online_approval_store import OnlineApprovalStore, ApprovalConflict, ApprovalStoreError
from app.flow.state_store import StoreBusy, file_lock
from test_online_approval import approval


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        from test_online_execution_barrier import make_test_domain
        self.root=Path(self.temp.name).resolve()/'approval'
        make_test_domain(self.root.parent,approval=self.root)
        self.store=OnlineApprovalStore(self.root)

    def test_save_restart_revision_and_revoke(self):
        self.store.save(approval(), expected_revision=0)
        self.assertEqual(OnlineApprovalStore(self.root).load('approval_1'),approval())
        with self.assertRaises(ApprovalConflict): self.store.save(approval(),expected_revision=0)
        revoked=self.store.revoke('approval_1',expected_revision=1)
        self.assertTrue(revoked.revoked)
        self.assertEqual(revoked.revision,2)
        self.assertEqual(self.store.load('approval_1',revision=2),revoked)
        with self.assertRaises(ApprovalConflict): self.store.load('approval_1',revision=1)

    def test_corruption_detected(self):
        self.store.save(approval(),expected_revision=0)
        path=self.root/'approvals.json'
        data=json.loads(path.read_text())
        data['records']['approval_1'][0]['approval']['browser']=True
        path.write_text(json.dumps(data))
        with self.assertRaises(ApprovalStoreError): self.store.load('approval_1')

    def test_atomic_failure_preserves_original(self):
        self.store.save(approval(),expected_revision=0)
        before=(self.root/'approvals.json').read_bytes()
        with patch('app.flow.online_approval_store.os.replace',side_effect=OSError('disk')):
            with self.assertRaises(ApprovalStoreError): self.store.revoke('approval_1',expected_revision=1)
        self.assertEqual((self.root/'approvals.json').read_bytes(),before)
        self.assertEqual(list(self.root.glob('*.tmp')),[])

    def test_lock_contention_is_distinct(self):
        with file_lock(self.root/'approvals.lock',root=self.root):
            with self.assertRaises(StoreBusy): self.store.save(approval(),expected_revision=0)

    def test_concurrent_same_revision_has_one_winner(self):
        def save(_):
            try: self.store.save(approval(),expected_revision=0); return 'saved'
            except StoreBusy: return 'busy'
            except ApprovalConflict: return 'conflict'
        with concurrent.futures.ThreadPoolExecutor(4) as pool: results=list(pool.map(save,range(8)))
        self.assertEqual(results.count('saved'),1)
        self.assertEqual(self.store.load('approval_1'),approval())

    def test_paths_and_missing_records(self):
        with self.assertRaises(ApprovalStoreError): self.store.load('../bad')
        with self.assertRaises(ApprovalStoreError): self.store.load('missing')
        with self.assertRaises(ApprovalStoreError): OnlineApprovalStore(Path('relative'))

    def test_history_revision_and_revocation_are_persistent(self):
        self.store.save(approval(),expected_revision=0)
        updated=replace(approval(),revision=2,browser=True)
        self.store.save(updated,expected_revision=1)
        self.assertEqual(self.store.load('approval_1'),updated)
        self.store.revoke('approval_1',expected_revision=2)
        with self.assertRaises(ApprovalConflict):
            self.store.save(replace(updated,revision=4),expected_revision=3)
        rows=json.loads((self.root/'approvals.json').read_text())['records']['approval_1']
        self.assertEqual(len(rows),3)
        self.assertFalse(rows[0]['approval']['browser'])

    def test_load_in_new_process(self):
        self.store.save(approval(),expected_revision=0)
        result=subprocess.run([sys.executable,'-B','-c',
            'from app.flow.online_approval_store import OnlineApprovalStore; '
            'import sys; print(OnlineApprovalStore(sys.argv[1]).load("approval_1").revision)',str(self.root)],
            capture_output=True,text=True,check=True)
        self.assertEqual(result.stdout.strip(),'1')

    def test_hardlinked_record_is_rejected(self):
        self.store.save(approval(),expected_revision=0)
        os.link(self.root/'approvals.json',self.root/'alias.json')
        with self.assertRaises(ApprovalStoreError): self.store.load('approval_1')

    def test_store_schema_and_duplicate_json_keys_rejected(self):
        path=self.root/'approvals.json'
        for raw in ('{"schema_version":true,"records":{}}',
                    '{"schema_version":1,"records":{},"extra":true}',
                    '{"schema_version":1,"records":{},"records":{}}'):
            path.write_text(raw)
            with self.assertRaises(ApprovalStoreError): self.store.load('approval_1')


if __name__ == '__main__': unittest.main()
