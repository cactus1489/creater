"""Prepare-only Runner/RunStore integration, with synthetic approval metadata."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from app.flow.online_approval import OnlineApproval
from app.flow.online_approval_store import OnlineApprovalStore
from app.flow.online_preflight import PreflightRequest
from app.flow.online_runner import OnlinePlan, run_online_prepare
from app.flow.online_run_store import OnlineRunRecord, OnlineRunStore, RunConflict, RunStoreError
from app.flow.online_execution_barrier import writer_guard


NOW=datetime(2026,12,9,12,tzinfo=timezone.utc)


class RunnerStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve()
        (self.root/'approval').mkdir()
        (self.root/'runs').mkdir()
        from test_online_execution_barrier import make_test_domain
        make_test_domain(self.root,approval=self.root/'approval',run=self.root/'runs')
        self.approvals=OnlineApprovalStore(self.root/'approval')
        self.runs=OnlineRunStore(self.root/'runs')
        self.approval=OnlineApproval('approval_1','google_flow','project_1','a'*64,'session_1',1,
            '2026-12-09T00:00:00+00:00','2026-12-10T00:00:00+00:00',browser=True,network=True,
            login=True,prompt=True,generation=True,origins=('https://example.test',),prompt_sha256='b'*64)
        self.approvals.save(self.approval,expected_revision=0)
        self.plan=OnlinePlan('google_flow','project_1','a'*64,'session_1',('prompt',))
        self.request=PreflightRequest('approval_1',1,'google_flow','project_1','a'*64,'session_1',
            ('prompt',),('https://example.test',),'b'*64)

    def prepare(self,**changes):
        args=dict(store=self.approvals,run_store=self.runs,job_id='job_1',plan=self.plan,
                  request=self.request,clock=lambda:NOW)
        args.update(changes)
        return run_online_prepare(**args)

    def test_prepared_is_saved_and_read_back(self):
        with patch.object(self.runs,'get',wraps=self.runs.get) as get:
            result=self.prepare()
        self.assertEqual(result.status,'prepare_only')
        self.assertEqual(result.record_id,'job_1')
        self.assertEqual(result.record_state,'prepared')
        self.assertEqual(result.record_revision,1)
        self.assertFalse(result.executed)
        self.assertEqual(get.call_count,1)
        item=self.runs.get('job_1')
        self.assertEqual(item.plan_id,result.plan_id)
        self.assertEqual(item.approval_id,'approval_1')
        self.assertEqual(item.expected_revision,1)
        self.assertEqual(item.plan,self.plan)

    def test_denial_does_not_touch_run_store(self):
        with patch.object(self.runs,'register',side_effect=AssertionError('register')):
            result=self.prepare(request=replace(self.request,prompt_sha256='c'*64))
        self.assertEqual(result.code,'ONLINE_PROMPT_MISMATCH')
        self.assertFalse((self.root/'runs'/'online_runs.json').exists())
        self.assertEqual(list((self.root/'runs').iterdir()),[])

    def test_repeated_prepare_does_not_write_another_record(self):
        first=self.prepare()
        path=self.root/'runs'/'online_runs.json'
        raw,mtime=path.read_bytes(),path.stat().st_mtime_ns
        second=self.prepare()
        self.assertEqual(second.status,'prepare_only')
        self.assertEqual(first.plan_id,second.plan_id)
        self.assertEqual(second.record_id,first.record_id)
        self.assertEqual(path.read_bytes(),raw)
        self.assertEqual(path.stat().st_mtime_ns,mtime)
        self.assertEqual(len(json.loads(raw)['records']['job_1']),1)

    def test_current_approval_revision_changed_conflicts_with_existing_record(self):
        self.prepare()
        before=(self.root/'runs'/'online_runs.json').read_bytes()
        self.approvals.save(replace(self.approval,revision=2),expected_revision=1)
        result=self.prepare(request=replace(self.request,expected_revision=2))
        self.assertEqual(result.code,'ONLINE_RUN_RECORD_CONFLICT')
        self.assertEqual(result.status,'denied')
        self.assertEqual((self.root/'runs'/'online_runs.json').read_bytes(),before)

    def test_same_plan_with_wrong_approval_evidence_conflicts(self):
        # The store's opaque plan reference is not proof of approval identity.
        pid=run_online_prepare(store=self.approvals,plan=self.plan,request=self.request,clock=lambda:NOW).plan_id
        for field,value in [('expected_revision',2),('approval_id','other')]:
            with self.subTest(field=field),tempfile.TemporaryDirectory() as directory:
                from test_online_execution_barrier import make_test_domain
                run_path=Path(directory).resolve()/'run'
                make_test_domain(run_path.parent,run=run_path)
                store=OnlineRunStore(run_path)
                item=OnlineRunRecord(pid,'job_1',self.plan,'approval_1',1)
                store.register(replace(item,**{field:value}))
                result=self.prepare(run_store=store)
                self.assertEqual(result.code,'ONLINE_RUN_RECORD_CONFLICT')

    def test_plan_and_job_identity_conflicts(self):
        pid=run_online_prepare(store=self.approvals,plan=self.plan,request=self.request,clock=lambda:NOW).plan_id
        self.runs.register(OnlineRunRecord(pid,'other_job',self.plan,'approval_1',1))
        result=self.prepare()
        self.assertEqual(result.code,'ONLINE_RUN_RECORD_CONFLICT')
        with self.assertRaises(RunStoreError):self.runs.get('job_1')

    def test_different_plan_for_existing_job_conflicts(self):
        self.runs.register(OnlineRunRecord('online_plan_'+'c'*64,'job_1',self.plan,'approval_1',1))
        self.assertEqual(self.prepare().code,'ONLINE_RUN_RECORD_CONFLICT')

    def test_existing_task_scope_mismatch_conflicts(self):
        pid=run_online_prepare(store=self.approvals,plan=self.plan,request=self.request,clock=lambda:NOW).plan_id
        self.runs.register(OnlineRunRecord(pid,'job_1',replace(self.plan,task_key='c'*64),'approval_1',1))
        self.assertEqual(self.prepare().code,'ONLINE_RUN_RECORD_CONFLICT')

    def test_nonprepared_record_never_resets_or_transitions(self):
        self.prepare()
        self.runs.transition('job_1','submitted_unknown',expected_record_revision=1)
        before=(self.root/'runs'/'online_runs.json').read_bytes()
        with patch.object(self.runs,'transition',side_effect=AssertionError('transition')):
            result=self.prepare()
        self.assertEqual(result.code,'ONLINE_RUN_RECORD_CONFLICT')
        self.assertEqual((self.root/'runs'/'online_runs.json').read_bytes(),before)

    def test_job_lock_covers_existing_lookup_and_readback(self):
        original_get=self.runs.get
        def get(job_id):
            from app.flow.state_store import StoreBusy
            with self.assertRaises(StoreBusy):
                with self.runs.job_lock(job_id):pass
            return original_get(job_id)
        with patch.object(self.runs,'get',side_effect=get):
            self.assertEqual(self.prepare().status,'prepare_only')
            self.assertEqual(self.prepare().status,'prepare_only')

    def test_busy_is_safe_and_no_retry(self):
        with writer_guard(self.runs.directory,'run'), self.runs.job_lock('job_1'):
            result=self.prepare()
        self.assertEqual(result.code,'ONLINE_RUN_STORE_BUSY')
        self.assertTrue(result.retryable)
        self.assertFalse((self.root/'runs'/'online_runs.json').exists())

    def test_parallel_prepare_has_one_record(self):
        with ThreadPoolExecutor(4) as pool:results=list(pool.map(lambda _:self.prepare(),range(10)))
        self.assertTrue(any(x.status=='prepare_only' for x in results))
        self.assertTrue(all(x.status=='prepare_only' or x.retryable for x in results))
        data=json.loads((self.root/'runs'/'online_runs.json').read_text())
        self.assertEqual(len(data['records']),1)
        self.assertEqual(len(data['records']['job_1']),1)
        self.assertEqual(self.prepare().status,'prepare_only')

    def test_corrupt_record_is_safe_and_preserved(self):
        self.prepare()
        path=self.root/'runs'/'online_runs.json'
        data=json.loads(path.read_text())
        data['records']['job_1'][0]['record']['expected_revision']=99
        path.write_text(json.dumps(data))
        raw=path.read_bytes()
        result=self.prepare()
        self.assertEqual(result.code,'ONLINE_RUN_STORE_INVALID')
        self.assertEqual(path.read_bytes(),raw)
        self.assertEqual(result.record_id,'')

    def test_readback_failure_preserves_committed_record(self):
        with patch.object(self.runs,'get',side_effect=RunStoreError('secret path')):
            result=self.prepare()
        self.assertEqual(result.code,'ONLINE_RUN_STORE_INVALID')
        self.assertEqual(result.record_id,'')
        self.assertEqual(self.runs.get('job_1').state,'prepared')
        self.assertEqual(self.prepare().status,'prepare_only')

    def test_wrong_readback_is_denied(self):
        wrong=OnlineRunRecord('online_plan_'+'d'*64,'other_job',self.plan,'approval_1',1)
        with patch.object(self.runs,'get',return_value=wrong):result=self.prepare()
        self.assertEqual(result.code,'ONLINE_RUN_RECORD_CONFLICT')
        self.assertEqual(result.record_id,'')

    def test_generation_denial_creates_no_record(self):
        result=self.prepare(plan=replace(self.plan,actions=('generation',)),request=replace(self.request,actions=('generation',)))
        self.assertEqual(result.code,'ONLINE_COST_CONTROL_REQUIRED')
        self.assertFalse((self.root/'runs'/'online_runs.json').exists())

    def test_expired_revoked_and_stale_revision_do_not_create_records(self):
        result=self.prepare(clock=lambda:datetime(2026,12,10,tzinfo=timezone.utc))
        self.assertEqual(result.code,'ONLINE_APPROVAL_EXPIRED')
        self.approvals.revoke('approval_1',expected_revision=1)
        result=self.prepare(request=replace(self.request,expected_revision=2))
        self.assertEqual(result.code,'ONLINE_APPROVAL_REVOKED')
        self.assertFalse((self.root/'runs'/'online_runs.json').exists())

    def test_optional_arguments_must_be_paired_and_valid(self):
        for changes in ({'run_store':None},{'job_id':None},{'job_id':'../bad'},{'run_store':self.approvals}):
            with self.subTest(changes=changes):self.assertEqual(self.prepare(**changes).code,'ONLINE_RUNNER_INVALID_INPUT')

    def test_old_register_duplicate_policy_unchanged(self):
        self.prepare()
        with self.assertRaises(RunConflict):self.runs.register(self.runs.get('job_1'))

    def test_no_transition_external_process_or_fake_engine(self):
        with patch.object(self.runs,'transition',side_effect=AssertionError('transition')), \
             patch('app.flow.engine.FlowEngine.tick',side_effect=AssertionError('engine')), \
             patch('app.flow.fake_runner.run_fake_job_once',side_effect=AssertionError('fake')), \
             patch('app.flow.browser_session.BrowserSession.start',side_effect=AssertionError('browser')), \
             patch('socket.socket',side_effect=AssertionError('network')), \
             patch('subprocess.Popen',side_effect=AssertionError('process')):
            result=self.prepare()
        self.assertEqual(result.status,'prepare_only')
        self.assertFalse(result.executed)
        self.assertEqual(result.record_state,'prepared')

    def test_import_order_has_no_cycle(self):
        for modules in [('online_runner','online_run_store'),('online_run_store','online_runner')]:
            code='; '.join('import app.flow.'+name for name in modules)
            child=subprocess.run([sys.executable,'-B','-c',code],capture_output=True,text=True,timeout=20)
            self.assertEqual(child.returncode,0,child.stderr)

    def test_reordered_actions_reuse_the_same_record(self):
        self.approvals.save(replace(self.approval,revision=2),expected_revision=1)
        first=self.prepare(plan=replace(self.plan,actions=('prompt','login')),
                           request=replace(self.request,actions=('login','prompt'),expected_revision=2))
        path=self.root/'runs'/'online_runs.json'
        raw=path.read_bytes()
        second=self.prepare(plan=replace(self.plan,actions=('login','prompt')),
                            request=replace(self.request,actions=('prompt','login'),expected_revision=2))
        self.assertEqual(first.status,'prepare_only')
        self.assertEqual(second.status,'prepare_only')
        self.assertEqual(first.plan_id,second.plan_id)
        self.assertEqual(path.read_bytes(),raw)

    def test_stale_revision_does_not_touch_runs(self):
        self.approvals.save(replace(self.approval,revision=2),expected_revision=1)
        with patch.object(self.runs,'register',side_effect=AssertionError('must not write')):
            self.assertEqual(self.prepare().code,'ONLINE_REVISION_MISMATCH')
        self.assertEqual(list((self.root/'runs').iterdir()),[])

    def test_plan_request_mismatch_does_not_touch_runs(self):
        with patch.object(self.runs,'register',side_effect=AssertionError('must not write')):
            self.assertEqual(self.prepare(plan=replace(self.plan,task_key='c'*64)).code,'ONLINE_RUNNER_PLAN_MISMATCH')
        self.assertEqual(list((self.root/'runs').iterdir()),[])

    def test_readback_busy_preserves_saved_record_for_explicit_retry(self):
        from app.flow.state_store import StoreBusy
        with patch.object(self.runs,'get',side_effect=StoreBusy('busy')):
            result=self.prepare()
        self.assertEqual(result.code,'ONLINE_RUN_STORE_BUSY')
        self.assertTrue(result.retryable)
        self.assertEqual(result.record_id,'')
        self.assertEqual(self.runs.get('job_1').state,'prepared')
        before=(self.root/'runs'/'online_runs.json').read_bytes()
        self.assertEqual(self.prepare().status,'prepare_only')
        self.assertEqual((self.root/'runs'/'online_runs.json').read_bytes(),before)

    def test_native_lock_validation_only_resolves_existing_lockfiles(self):
        original=Path.resolve
        runs_root=self.root/'runs'
        def resolve(path,*args,**kwargs):
            if path.is_relative_to(runs_root) and path.suffix=='.lock' and not path.exists():
                raise AssertionError('Windows non-strict resolve race on missing lock')
            return original(path,*args,**kwargs)
        with patch.object(Path,'resolve',resolve):
            self.assertEqual(self.prepare().status,'prepare_only')


if __name__ == '__main__':unittest.main()
