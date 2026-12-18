"""Prepare-only runner tests; evidence and approvals are wholly synthetic."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace, asdict
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.flow.online_approval import OnlineApproval, UploadEvidence
from app.flow.online_approval_store import OnlineApprovalStore
from app.flow.online_preflight import PreflightRequest, PreflightResult, OnlinePreflight
from app.flow.online_runner import OnlinePlan, run_online_prepare
from app.flow.state_store import file_lock


NOW = datetime(2026,12,9,12,tzinfo=timezone.utc)


def approved(**changes):
    data=dict(approval_id='approval_1',service='google_flow',project_id='project_1',task_key='a'*64,
              session_id='session_1',revision=1,valid_from='2026-12-09T00:00:00+00:00',
              expires_at='2026-12-10T00:00:00+00:00',browser=True,network=True,login=True,
              prompt=True,upload=True,generation=True,download=True,
              origins=('https://example.test',),prompt_sha256='b'*64,
              uploads=(UploadEvidence('c'*64,10,'image'),),root_ids=('local',))
    data.update(changes)
    return OnlineApproval(**data)


def request(**changes):
    data=dict(approval_id='approval_1',expected_revision=1,service='google_flow',project_id='project_1',
              task_key='a'*64,session_id='session_1',actions=('prompt',),
              origins=('https://example.test',),prompt_sha256='b'*64)
    data.update(changes)
    return PreflightRequest(**data)


def plan(**changes):
    data=dict(service='google_flow',project_id='project_1',task_key='a'*64,session_id='session_1',actions=('prompt',))
    data.update(changes)
    return OnlinePlan(**data)


class OnlineRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        from test_online_execution_barrier import make_test_domain
        self.root=Path(self.temp.name).resolve()/'approval'
        make_test_domain(self.root.parent,approval=self.root)
        self.store=OnlineApprovalStore(self.root)
        self.store.save(approved(),expected_revision=0)

    def run_plan(self, p=None, r=None, **kwargs):
        return run_online_prepare(store=self.store,plan=p if p is not None else plan(),
                                  request=r if r is not None else request(),clock=lambda:NOW,**kwargs)

    def test_success_only_means_prepared(self):
        before=(self.root/'approvals.json').read_bytes()
        result=self.run_plan()
        self.assertEqual(result.status,'prepare_only')
        self.assertEqual(result.code,'ONLINE_RUNNER_PREPARED')
        self.assertFalse(result.executed)
        self.assertEqual(result.expected_revision,1)
        self.assertEqual(result.approval_revision,1)
        self.assertRegex(result.plan_id,r'^online_plan_[a-f0-9]{64}$')
        self.assertEqual((self.root/'approvals.json').read_bytes(),before)

    def test_permission_denial_is_preserved(self):
        self.store.save(replace(approved(),revision=2,prompt=False),expected_revision=1)
        result=self.run_plan(r=request(expected_revision=2))
        self.assertEqual(result.status,'denied')
        self.assertEqual(result.code,'ONLINE_PERMISSION_DENIED')
        self.assertFalse(result.executed)

    def test_expiry_and_revocation(self):
        result=run_online_prepare(store=self.store,plan=plan(),request=request(),
                                  clock=lambda:datetime(2026,12,10,tzinfo=timezone.utc))
        self.assertEqual(result.code,'ONLINE_APPROVAL_EXPIRED')
        self.store.revoke('approval_1',expected_revision=1)
        self.assertEqual(self.run_plan(r=request(expected_revision=2)).code,'ONLINE_APPROVAL_REVOKED')

    def test_revision_is_not_automatically_updated(self):
        self.store.save(replace(approved(),revision=2),expected_revision=1)
        result=self.run_plan()
        self.assertEqual(result.code,'ONLINE_REVISION_MISMATCH')
        self.assertEqual(result.expected_revision,1)
        self.assertEqual(result.approval_revision,2)

    def test_plan_request_identity_mismatch_before_preflight(self):
        for key,value in [('service','other'),('project_id','other'),('task_key','d'*64),('session_id','other')]:
            with self.subTest(key=key),patch.object(OnlinePreflight,'check',side_effect=AssertionError('must not check')) as check:
                result=self.run_plan(p=plan(**{key:value}))
                self.assertEqual(result.code,'ONLINE_RUNNER_PLAN_MISMATCH')
                check.assert_not_called()

    def test_consistent_but_unapproved_scope_is_denied(self):
        for key,value in [('service','other'),('project_id','other'),('task_key','d'*64),('session_id','other')]:
            with self.subTest(key=key):
                self.assertEqual(self.run_plan(p=plan(**{key:value}),r=request(**{key:value})).code,'ONLINE_SCOPE_MISMATCH')

    def test_plan_cannot_hide_generation(self):
        result=self.run_plan(p=plan(actions=('generation',)))
        self.assertEqual(result.code,'ONLINE_RUNNER_PLAN_MISMATCH')
        result=self.run_plan(p=plan(actions=('generation',)),r=request(actions=('generation',)))
        self.assertEqual(result.code,'ONLINE_COST_CONTROL_REQUIRED')
        self.assertFalse(result.executed)

    def test_store_busy_and_no_retry(self):
        with file_lock(self.root/'approvals.lock',root=self.root):
            with patch.object(self.store,'load',wraps=self.store.load) as load:
                result=self.run_plan()
                self.assertEqual(load.call_count,1)
        self.assertEqual(result.code,'ONLINE_APPROVAL_STORE_BUSY')
        self.assertTrue(result.retryable)
        self.assertEqual(result.status,'denied')

    def test_stable_id_and_order_independence(self):
        first=self.run_plan()
        self.assertEqual(first.plan_id,self.run_plan().plan_id)
        p=plan(actions=('download','prompt'))
        r=request(actions=('prompt','download'),root_id='local')
        result=self.run_plan(p=p,r=r)
        self.assertEqual(result.plan_id,self.run_plan(p=replace(p,actions=tuple(reversed(p.actions))),
                         r=replace(r,actions=tuple(reversed(r.actions)))).plan_id)
        self.assertEqual(result.status,'prepare_only')

    def test_distinct_scopes_have_distinct_plan_ids(self):
        baseline=self.run_plan().plan_id
        for changes in ({'prompt_sha256':'d'*64},{'expected_revision':2},{'approval_id':'other'},
                        {'origins':('https://other.test',)},{'root_id':'other'},
                        {'uploads':(UploadEvidence('e'*64,5,'audio'),)}):
            with self.subTest(changes=changes):
                self.assertNotEqual(baseline,self.run_plan(r=request(**changes)).plan_id)

    def test_direct_preflight_call(self):
        with patch.object(OnlinePreflight,'check',autospec=True,return_value=PreflightResult(True,'ONLINE_PREFLIGHT_OK',1)) as check:
            result=self.run_plan()
        self.assertEqual(check.call_count,1)
        self.assertEqual(check.call_args.args[1].expected_revision,1)
        self.assertEqual(result.status,'prepare_only')

    def test_internal_error_and_unknown_code_are_sanitized(self):
        for effect in (RuntimeError('secret D:/private/face.png'),):
            with patch.object(OnlinePreflight,'check',side_effect=effect):
                result=self.run_plan()
            self.assertEqual(result.code,'ONLINE_RUNNER_INTERNAL_ERROR')
            self.assertNotIn('secret',repr(result))
            self.assertNotIn('face.png',repr(result))
        with patch.object(OnlinePreflight,'check',return_value=PreflightResult(False,'secret path')):
            result=self.run_plan()
        self.assertEqual(result.code,'ONLINE_RUNNER_PREFLIGHT_DENIED')

    def test_no_external_or_fake_execution(self):
        with patch('app.flow.engine.FlowEngine.tick',side_effect=AssertionError('engine')), \
             patch('app.flow.fake_runner.run_fake_job_once',side_effect=AssertionError('fake runner')), \
             patch('app.flow.fake_adapter.FakeFlowAdapter.download',side_effect=AssertionError('download')), \
             patch('app.flow.browser_session.BrowserSession.start',side_effect=AssertionError('browser')), \
             patch('socket.socket',side_effect=AssertionError('network')), \
             patch('subprocess.Popen',side_effect=AssertionError('process')):
            result=self.run_plan()
        self.assertEqual(result.status,'prepare_only')

    def test_only_safe_summary_is_returned(self):
        result=asdict(self.run_plan())
        self.assertNotIn('request',result)
        self.assertNotIn('plan',result)
        self.assertNotIn('approval',result)
        self.assertNotIn('example.test',repr(result))
        self.assertNotIn(str(self.root),repr(result))

    def test_missing_corrupt_and_invalid_store(self):
        self.assertEqual(self.run_plan(r=request(approval_id='missing')).code,'ONLINE_APPROVAL_NOT_FOUND')
        (self.root/'approvals.json').write_text('secret')
        self.assertEqual(self.run_plan().code,'ONLINE_APPROVAL_STORE_INVALID')
        result=run_online_prepare(store=approved(),plan=plan(),request=request())
        self.assertEqual(result.code,'ONLINE_RUNNER_INVALID_INPUT')

    def test_invalid_plan_inputs(self):
        for changes in ({'task_key':'bad'},{'actions':()},{'actions':['browser']},{'actions':('unknown',)},
                        {'service':''},{'actions':('browser','browser')}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):plan(**changes)
        result=run_online_prepare(store=self.store,plan=None,request=request())
        self.assertEqual(result.code,'ONLINE_RUNNER_INVALID_INPUT')

    def test_parallel_prepares_are_stable_or_busy(self):
        with ThreadPoolExecutor(4) as pool:results=list(pool.map(lambda _:self.run_plan(),range(8)))
        self.assertTrue(any(x.status=='prepare_only' for x in results))
        self.assertEqual(len({x.plan_id for x in results}),1)
        self.assertTrue(all(x.status=='prepare_only' or x.code=='ONLINE_APPROVAL_STORE_BUSY' for x in results))

    def test_generation_block_survives_preflight_change(self):
        with patch.object(OnlinePreflight,'check',return_value=PreflightResult(True,'ONLINE_PREFLIGHT_OK',1)):
            result=self.run_plan(p=plan(actions=('generation',)),r=request(actions=('generation',)))
        self.assertEqual(result.status,'denied')
        self.assertEqual(result.code,'ONLINE_COST_CONTROL_REQUIRED')

    def test_inconsistent_preflight_success_is_never_prepared(self):
        for response in (None,PreflightResult(True,'secret path',1),PreflightResult(True,'ONLINE_PREFLIGHT_OK',2)):
            with self.subTest(response=response),patch.object(OnlinePreflight,'check',return_value=response):
                result=self.run_plan()
                self.assertEqual(result.code,'ONLINE_RUNNER_PREFLIGHT_DENIED')
                self.assertEqual(result.status,'denied')
                self.assertNotIn('secret',repr(result))

    def test_ordering_of_evidence_does_not_change_identity(self):
        one=UploadEvidence('c'*64,10,'image')
        two=UploadEvidence('d'*64,20,'audio')
        r=request(uploads=(one,two),origins=('https://example.test','https://other.test'))
        first=self.run_plan(r=r)
        second=self.run_plan(r=replace(r,uploads=(two,one),origins=tuple(reversed(r.origins))))
        self.assertEqual(first.plan_id,second.plan_id)
        self.assertEqual(first.status,'denied')

    def test_latest_approval_is_read_on_each_prepare(self):
        self.assertEqual(self.run_plan().status,'prepare_only')
        self.store.revoke('approval_1',expected_revision=1)
        result=self.run_plan(r=request(expected_revision=2))
        self.assertEqual(result.code,'ONLINE_APPROVAL_REVOKED')
        self.assertFalse(result.executed)


if __name__ == '__main__':unittest.main()
