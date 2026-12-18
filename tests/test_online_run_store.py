"""Local record-only state transitions, with synthetic plans and no execution."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from app.flow.online_runner import OnlinePlan
from app.flow.online_run_store import OnlineRunRecord, OnlineRunStore, RunStoreError, RunConflict, RunTransitionError
from app.flow.state_store import StoreBusy


def record(job_id='job_1', **changes):
    values=dict(plan_id='online_plan_'+hashlib.sha256(job_id.encode()).hexdigest(),job_id=job_id,
                plan=OnlinePlan('google_flow','project_1','a'*64,'session_1',('prompt',)),
                approval_id='approval_1',expected_revision=1)
    values.update(changes)
    return OnlineRunRecord(**values)


class OnlineRunStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        from test_online_execution_barrier import make_test_domain
        self.root=Path(self.temp.name).resolve()/'run'
        make_test_domain(self.root.parent,run=self.root)
        self.store=OnlineRunStore(self.root)

    def test_register_load_and_serialization(self):
        item=record()
        self.assertEqual(OnlineRunRecord.from_json(item.to_json()),item)
        self.assertEqual(self.store.register(item),item)
        self.assertEqual(self.store.get('job_1'),item)
        self.assertTrue((self.root/'online_runs.json').is_file())

    def test_duplicate_plan_and_job_are_rejected(self):
        self.store.register(record())
        before=(self.root/'online_runs.json').read_bytes()
        for item in (record(),record('other',plan_id=record().plan_id),record(plan_id='online_plan_'+'b'*64)):
            with self.subTest(item=item),self.assertRaises(RunConflict):self.store.register(item)
        self.assertEqual((self.root/'online_runs.json').read_bytes(),before)

    def test_only_prepared_initial_records(self):
        for state in ('submitted_unknown','submitted_confirmed','completed','failed','registration_pending','registered','manual_review_required'):
            with self.subTest(state=state),self.assertRaises(RunTransitionError):
                self.store.register(record(state=state))
        with self.assertRaises(RunConflict):self.store.register(record(revision=2))

    def test_lifecycle_records_only(self):
        self.store.register(record())
        for revision,state in enumerate(('submitted_unknown','submitted_confirmed','completed','registration_pending','registered'),1):
            updated=self.store.transition('job_1',state,expected_record_revision=revision)
            self.assertEqual(updated.state,state)
            self.assertEqual(updated.revision,revision+1)
            self.assertEqual(updated.expected_revision,1)
        self.assertEqual(OnlineRunStore(self.root).get('job_1').state,'registered')

    def test_unknown_never_returns_to_prepared_or_resubmits(self):
        self.store.register(record())
        unknown=self.store.transition('job_1','submitted_unknown',expected_record_revision=1)
        for state in ('prepared','submitted_unknown','completed','registered'):
            with self.subTest(state=state),self.assertRaises(RunTransitionError):
                self.store.transition('job_1',state,expected_record_revision=2)
        self.assertEqual(self.store.get('job_1'),unknown)
        reviewed=self.store.transition('job_1','manual_review_required',expected_record_revision=2)
        with self.assertRaises(RunTransitionError):
            self.store.transition('job_1','prepared',expected_record_revision=3)
        self.assertEqual(self.store.get('job_1'),reviewed)

    def test_all_state_edges_are_checked(self):
        edges={
            'prepared':{'submitted_unknown','failed'},
            'submitted_unknown':{'submitted_confirmed','manual_review_required'},
            'submitted_confirmed':{'completed','failed','manual_review_required'},
            'completed':{'registration_pending','manual_review_required'},
            'registration_pending':{'registered','manual_review_required'},
            'registered':set(),'failed':set(),'manual_review_required':set(),
        }
        for source in edges:
            for target in edges:
                item=record(state=source)
                if target in edges[source]:
                    self.assertEqual(item.move(target).state,target)
                else:
                    with self.subTest(source=source,target=target),self.assertRaises(RunTransitionError):item.move(target)

    def test_stale_and_invalid_revisions(self):
        self.store.register(record())
        for revision in (0,2,True,'1',None):
            with self.subTest(revision=revision),self.assertRaises(RunConflict):
                self.store.transition('job_1','failed',expected_record_revision=revision)
        self.assertEqual(self.store.get('job_1').revision,1)

    def test_job_lock_contention_and_other_job_isolation(self):
        self.store.register(record())
        self.store.register(record('job_2'))
        from app.flow.online_execution_barrier import writer_guard
        with writer_guard(self.store.directory,'run'), self.store.job_lock('job_1'):
            with self.assertRaises(StoreBusy):self.store.transition('job_1','failed',expected_record_revision=1)
            self.assertEqual(self.store.transition('job_2','failed',expected_record_revision=1).state,'failed')
            self.assertEqual(self.store.get('job_1').state,'prepared')
        self.assertEqual(self.store.get('job_2').state,'failed')

    def test_concurrent_same_job_has_one_winner(self):
        self.store.register(record())
        def transition(_):
            try:self.store.transition('job_1','failed',expected_record_revision=1);return 'saved'
            except StoreBusy:return 'busy'
            except RunConflict:return 'conflict'
        with ThreadPoolExecutor(4) as pool:results=list(pool.map(transition,range(8)))
        self.assertEqual(results.count('saved'),1)
        self.assertEqual(self.store.get('job_1').revision,2)

    def test_independent_records_survive_updates(self):
        first,second=record(),record('job_2')
        self.store.register(first)
        self.store.register(second)
        self.store.transition('job_1','failed',expected_record_revision=1)
        self.assertEqual(self.store.get('job_2'),second)

    def test_atomic_replace_failure_keeps_previous_record(self):
        self.store.register(record())
        before=(self.root/'online_runs.json').read_bytes()
        with patch('app.flow.online_run_store.os.replace',side_effect=OSError('secret')):
            with self.assertRaises(RunStoreError):self.store.transition('job_1','failed',expected_record_revision=1)
        self.assertEqual((self.root/'online_runs.json').read_bytes(),before)
        self.assertEqual(list(self.root.glob('*.tmp')),[])
        self.assertEqual(self.store.get('job_1'),record())

    def test_first_publish_failure_leaves_no_record(self):
        with patch('app.flow.online_run_store.os.replace',side_effect=OSError('disk')):
            with self.assertRaises(RunStoreError):self.store.register(record())
        self.assertFalse((self.root/'online_runs.json').exists())
        self.assertEqual(list(self.root.glob('*.tmp')),[])

    def test_corruption_does_not_get_overwritten(self):
        self.store.register(record())
        path=self.root/'online_runs.json'
        data=json.loads(path.read_text())
        data['records']['job_1'][0]['record']['expected_revision']=99
        path.write_text(json.dumps(data))
        before=path.read_bytes()
        with self.assertRaises(RunStoreError):self.store.get('job_1')
        with self.assertRaises(RunStoreError):self.store.register(record('job_2'))
        self.assertEqual(path.read_bytes(),before)

    def test_history_chain_and_immutable_identity(self):
        self.store.register(record())
        self.store.transition('job_1','failed',expected_record_revision=1)
        path=self.root/'online_runs.json'
        data=json.loads(path.read_text())
        row=data['records']['job_1'][1]
        row['record']['approval_id']='changed'
        payload={key:row[key] for key in ('record','previous_sha256')}
        row['sha256']=hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode()).hexdigest()
        path.write_text(json.dumps(data))
        with self.assertRaises(RunStoreError):self.store.get('job_1')

    def test_restarted_process_reads_persisted_record(self):
        self.store.register(record())
        completed=subprocess.run([sys.executable,'-B','-c',
            'from app.flow.online_run_store import OnlineRunStore; import sys; '
            'r=OnlineRunStore(sys.argv[1]).get("job_1"); print(r.state,r.revision,r.expected_revision)',str(self.root)],
            capture_output=True,text=True,check=True)
        self.assertEqual(completed.stdout.strip(),'prepared 1 1')

    def test_paths_and_missing_records(self):
        for path in (Path('relative'),self.root/'missing',self.root/'..',Path(self.root.anchor)):
            with self.subTest(path=path),self.assertRaises(RunStoreError):OnlineRunStore(path)
        for job in ('../escape','missing'):
            with self.assertRaises(RunStoreError):self.store.get(job)
        with self.assertRaises(RunStoreError):
            with self.store.job_lock('../escape'):pass

    def test_hardlink_rejection(self):
        self.store.register(record())
        os.link(self.root/'online_runs.json',self.root/'alias.json')
        with self.assertRaises(RunStoreError):self.store.get('job_1')

    def test_directory_symlink_rejection(self):
        target=self.root/'target'
        target.mkdir()
        try:(self.root/'linked').symlink_to(target,target_is_directory=True)
        except OSError:self.skipTest('Windows symlink creation privilege unavailable')
        with self.assertRaises(RunStoreError):OnlineRunStore(self.root/'linked')

    def test_fsync_failure_keeps_previous_record(self):
        self.store.register(record())
        before=(self.root/'online_runs.json').read_bytes()
        with patch('app.flow.online_run_store.os.fsync',side_effect=OSError('disk')):
            with self.assertRaises(RunStoreError):self.store.transition('job_1','failed',expected_record_revision=1)
        self.assertEqual((self.root/'online_runs.json').read_bytes(),before)
        self.assertEqual(list(self.root.glob('*.tmp')),[])

    def test_invalid_store_schema_and_duplicate_keys(self):
        path=self.root/'online_runs.json'
        for raw in ('{"schema_version":true,"records":{}}',
                    '{"schema_version":2,"records":{}}',
                    '{"schema_version":1,"records":{},"extra":true}',
                    '{"schema_version":1,"records":{},"records":{}}'):
            path.write_text(raw)
            with self.subTest(raw=raw),self.assertRaises(RunStoreError):self.store.get('job_1')

    def test_rehashed_invalid_history_transition_is_rejected(self):
        self.store.register(record())
        self.store.transition('job_1','submitted_unknown',expected_record_revision=1)
        path=self.root/'online_runs.json'
        data=json.loads(path.read_text())
        row=data['records']['job_1'][1]
        row['record']['state']='prepared'
        payload={key:row[key] for key in ('record','previous_sha256')}
        row['sha256']=hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode()).hexdigest()
        path.write_text(json.dumps(data))
        with self.assertRaises(RunStoreError):self.store.get('job_1')

    def test_concurrent_duplicate_plan_across_jobs(self):
        plan_id=record().plan_id
        def register(index):
            try:self.store.register(record('job_'+str(index),plan_id=plan_id));return 'saved'
            except StoreBusy:return 'busy'
            except RunConflict:return 'conflict'
        with ThreadPoolExecutor(4) as pool:results=list(pool.map(register,range(8)))
        self.assertEqual(results.count('saved'),1)
        data=json.loads((self.root/'online_runs.json').read_text())
        self.assertEqual(len(data['records']),1)

    def test_strict_model_and_json(self):
        for changes in ({'plan_id':'bad'},{'job_id':'../bad'},{'expected_revision':True},
                        {'revision':0},{'schema_version':True},{'schema_version':2},{'state':'other'},
                        {'plan':{}},{'approval_id':''}):
            with self.subTest(changes=changes),self.assertRaises(RunStoreError):record(**changes)
        data=record().to_dict()
        for raw in ('{}','[]','{"x":1,"x":2}',json.dumps({**data,'extra':True})):
            with self.assertRaises(RunStoreError):OnlineRunRecord.from_json(raw)

    def test_no_runner_browser_network_or_engine(self):
        with patch('app.flow.online_runner.run_online_prepare',side_effect=AssertionError('runner')), \
             patch('app.flow.engine.FlowEngine.tick',side_effect=AssertionError('engine')), \
             patch('app.flow.browser_session.BrowserSession.start',side_effect=AssertionError('browser')), \
             patch('socket.socket',side_effect=AssertionError('network')), \
             patch('subprocess.Popen',side_effect=AssertionError('process')):
            self.store.register(record())
            self.assertEqual(self.store.get('job_1').state,'prepared')
            self.assertEqual(self.store.transition('job_1','submitted_unknown',expected_record_revision=1).state,'submitted_unknown')


if __name__ == '__main__':unittest.main()
