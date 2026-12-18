"""Synthetic approval boundaries only; no browser or user payload files."""
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from app.flow.online_approval import OnlineApproval, UploadEvidence
from app.flow.online_approval_store import OnlineApprovalStore
from app.flow.online_preflight import PreflightRequest, OnlinePreflight
from app.flow.online_runner import OnlinePlan, run_online_prepare
from app.flow.online_run_store import OnlineRunStore, RunStoreError
from app.flow.online_browser_port import OnlineBrowserPort, SimulatedBrowserRuntime
from app.flow.online_execution_barrier import writer_guard


NOW=datetime(2026,12,9,12,tzinfo=timezone.utc)
TEXT='synthetic boundary prompt'
PROMPT_SHA=hashlib.sha256(TEXT.encode('utf-8')).hexdigest()
ITEM=UploadEvidence('b'*64,12,'image')


class OnlineBrowserPortTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve()
        (self.root/'approvals').mkdir()
        (self.root/'runs').mkdir()
        from test_online_execution_barrier import make_test_domain
        self.barrier=make_test_domain(self.root,approval=self.root/'approvals',run=self.root/'runs')
        self.approvals=OnlineApprovalStore(self.root/'approvals')
        self.runs=OnlineRunStore(self.root/'runs')
        self.grant=OnlineApproval('approval_1','google_flow','project_1','a'*64,'session_1',1,
            '2026-12-09T00:00:00+00:00','2026-12-10T00:00:00+00:00',browser=True,network=True,
            login=True,prompt=True,upload=True,origins=('https://example.test','https://other.test'),
            prompt_sha256=PROMPT_SHA,uploads=(ITEM,UploadEvidence('c'*64,20,'audio')))
        self.approvals.save(self.grant,expected_revision=0)
        self.plan=OnlinePlan('google_flow','project_1','a'*64,'session_1',('prompt','upload'))
        self.request=PreflightRequest('approval_1',1,'google_flow','project_1','a'*64,'session_1',
            ('prompt','upload'),('https://example.test',),PROMPT_SHA,(ITEM,))
        self.prepared=run_online_prepare(store=self.approvals,run_store=self.runs,job_id='job_1',
            plan=self.plan,request=self.request,clock=lambda:NOW)
        self.assertEqual(self.prepared.status,'prepare_only')
        self.runtime=SimulatedBrowserRuntime()
        self.factory=Mock(return_value=self.runtime)
        self.port=self.make_port()
        self.addCleanup(self.port.close)

    def make_port(self,**changes):
        args=dict(barrier=self.barrier,approval_store=self.approvals,run_store=self.runs,job_id='job_1',
                  plan_id=self.prepared.plan_id,plan=self.plan,request=self.request,
                  runtime_factory=self.factory,clock=lambda:NOW)
        args.update(changes)
        return OnlineBrowserPort(**args)

    def activate(self):
        result=self.port.start()
        self.assertTrue(result.ok,result.code)
        self.assertTrue(self.port.navigate('https://example.test/fixture').ok)

    def test_start_prepares_only_simulated_runtime(self):
        result=self.port.start()
        self.assertTrue(result.ok)
        self.assertTrue(result.simulated_only)
        self.assertFalse(result.executed)
        self.assertTrue(self.port.session_active())
        self.factory.assert_called_once_with()

    def test_denial_before_factory(self):
        self.approvals.save(replace(self.grant,revision=2,browser=False),expected_revision=1)
        result=self.port.start()
        self.assertFalse(result.ok)
        self.factory.assert_not_called()
        self.assertFalse(self.port.session_active())

    def test_mismatched_plan_id_before_factory(self):
        port=self.make_port(plan_id='online_plan_'+'d'*64)
        self.assertEqual(port.start().code,'ONLINE_PORT_RECORD_MISMATCH')
        self.factory.assert_not_called()

    def test_mismatched_job_before_factory(self):
        port=self.make_port(job_id='other_job')
        self.assertFalse(port.start().ok)
        self.factory.assert_not_called()

    def test_request_scope_not_bound_to_prepared_plan(self):
        port=self.make_port(request=replace(self.request,origins=('https://other.test',)))
        self.assertFalse(port.start().ok)
        self.factory.assert_not_called()

    def test_record_approval_identity_mismatch(self):
        original=self.runs.get('job_1')
        for fields in ({'approval_id':'other'},{'expected_revision':2},{'plan':replace(self.plan,task_key='d'*64)}):
            with self.subTest(fields=fields),patch.object(self.runs,'get',return_value=replace(original,**fields)):
                self.assertFalse(self.make_port().start().ok)
        self.factory.assert_not_called()

    def test_nonprepared_record_is_refused(self):
        self.runs.transition('job_1','submitted_unknown',expected_record_revision=1)
        self.assertFalse(self.port.start().ok)
        self.factory.assert_not_called()

    def test_revision_change_blocks_next_action(self):
        self.activate()
        before=len(self.runtime.requests)
        self.approvals.save(replace(self.grant,revision=2),expected_revision=1)
        result=self.port.fill_prompt(TEXT)
        self.assertEqual(result.code,'ONLINE_REVISION_MISMATCH')
        self.assertEqual(len(self.runtime.requests),before)
        self.assertTrue(self.runtime.closed)
        self.assertFalse(self.port.session_active())

    def test_revocation_blocks_and_closes(self):
        self.activate()
        self.approvals.revoke('approval_1',expected_revision=1)
        result=self.port.login_status()
        self.assertEqual(result.code,'ONLINE_APPROVAL_REVOKED')
        self.assertTrue(self.runtime.closed)

    def test_expiry_before_factory_and_during_session(self):
        expired=lambda:datetime(2026,12,10,tzinfo=timezone.utc)
        self.assertEqual(self.make_port(clock=expired).start().code,'ONLINE_APPROVAL_EXPIRED')
        self.factory.assert_not_called()
        values=[NOW]
        self.port=self.make_port(clock=lambda:values[0])
        self.activate()
        values[0]=expired()
        self.assertEqual(self.port.request_manual_login().code,'ONLINE_APPROVAL_EXPIRED')
        self.assertTrue(self.runtime.closed)

    def test_run_store_busy_refuses_factory(self):
        with writer_guard(self.runs.directory,'run'), self.runs.job_lock('job_1'):
            result=self.port.start()
        self.assertEqual(result.code,'ONLINE_PORT_RUN_STORE_BUSY')
        self.assertTrue(result.retryable)
        self.factory.assert_not_called()

    def test_approval_store_busy_refuses_factory(self):
        from app.flow.state_store import file_lock
        with file_lock(self.approvals.lock_path,root=self.approvals.directory):
            result=self.port.start()
        self.assertEqual(result.code,'ONLINE_APPROVAL_STORE_BUSY')
        self.factory.assert_not_called()

    def test_store_failure_is_sanitized(self):
        with patch.object(self.runs,'get',side_effect=RunStoreError('secret path')):
            result=self.port.start()
        self.assertEqual(result.code,'ONLINE_PORT_RUN_STORE_INVALID')
        self.assertNotIn('secret',repr(result))
        self.factory.assert_not_called()

    def test_preflight_precedes_every_dispatched_operation(self):
        self.activate()
        original=OnlinePreflight.check
        seen=[]
        def check(gate,request):
            result=original(gate,request)
            seen.append((request.actions,result.allowed))
            return result
        original_request=self.runtime.request
        def dispatch(action,evidence):
            self.assertTrue(seen)
            self.assertEqual(seen[-1][1],True)
            expected={'navigate':'network','request_manual_login':'login','login_status':'login',
                      'fill_prompt':'prompt','upload_references':'upload'}[action]
            self.assertEqual(seen[-1][0],(expected,))
            seen.clear()
            original_request(action,evidence)
        with patch.object(OnlinePreflight,'check',check),patch.object(self.runtime,'request',side_effect=dispatch):
            for result in (self.port.navigate('https://example.test/next'),self.port.request_manual_login(),
                           self.port.login_status(),self.port.fill_prompt(TEXT),self.port.upload_references((ITEM,))):
                self.assertTrue(result.ok,result.code)

    def test_prompt_hash_mismatch_does_not_dispatch(self):
        self.activate()
        before=len(self.runtime.requests)
        result=self.port.fill_prompt('changed synthetic prompt')
        self.assertEqual(result.code,'ONLINE_PROMPT_MISMATCH')
        self.assertEqual(len(self.runtime.requests),before)

    def test_upload_mismatches_do_not_dispatch(self):
        for item in (replace(ITEM,sha256='d'*64),replace(ITEM,size_bytes=13),replace(ITEM,kind='audio')):
            with self.subTest(item=item):
                runtime=SimulatedBrowserRuntime()
                port=self.make_port(runtime_factory=lambda:runtime)
                self.assertTrue(port.start().ok)
                self.assertTrue(port.navigate('https://example.test').ok)
                before=len(runtime.requests)
                self.assertEqual(port.upload_references((item,)).code,'ONLINE_UPLOAD_MISMATCH')
                self.assertEqual(len(runtime.requests),before)

    def test_broader_approval_does_not_expand_plan(self):
        self.activate()
        result=self.port.navigate('https://other.test')
        self.assertFalse(result.ok)
        self.assertEqual(result.code,'ONLINE_PORT_SCOPE_OUTSIDE_PLAN')

    def test_approved_upload_outside_plan_is_blocked(self):
        self.activate()
        result=self.port.upload_references((UploadEvidence('c'*64,20,'audio'),))
        self.assertEqual(result.code,'ONLINE_PORT_SCOPE_OUTSIDE_PLAN')

    def test_websocket_and_unknown_transports_blocked(self):
        for url in ('wss://example.test','ws://example.test','http://example.test','file:///x','https://user@example.test'):
            with self.subTest(url=url):
                runtime=SimulatedBrowserRuntime()
                port=self.make_port(runtime_factory=lambda:runtime)
                self.assertTrue(port.start().ok)
                self.assertFalse(port.navigate(url).ok)
                self.assertEqual(runtime.requests,[])

    def test_only_metadata_reaches_surrogate(self):
        self.activate()
        self.assertTrue(self.port.fill_prompt(TEXT).ok)
        self.assertTrue(self.port.upload_references((ITEM,)).ok)
        raw=repr(self.runtime.requests)
        self.assertNotIn(TEXT,raw)
        self.assertNotIn('/fixture',raw)
        self.assertNotIn(str(self.root),raw)
        self.assertIn(PROMPT_SHA,raw)
        self.assertEqual(self.port.login_status().login_state,'unknown')

    def test_close_works_without_any_approval_or_store_access(self):
        self.activate()
        self.approvals.revoke('approval_1',expected_revision=1)
        with patch.object(OnlinePreflight,'check',side_effect=AssertionError('approval')), \
             patch.object(self.runs,'get',side_effect=AssertionError('record')):
            self.assertTrue(self.port.close().ok)
            self.assertTrue(self.port.close().ok)
        self.assertTrue(self.runtime.closed)
        self.assertFalse(self.port.session_active())

    def test_close_failure_retains_resource_for_retry(self):
        self.activate()
        with patch.object(self.runtime,'close',side_effect=RuntimeError('secret')):
            result=self.port.close()
        self.assertEqual(result.code,'ONLINE_PORT_CLOSE_FAILED')
        self.assertFalse(self.port.session_active())
        self.assertTrue(self.port.close().ok)
        self.assertTrue(self.runtime.closed)

    def test_factory_failure_and_non_surrogate_result_are_denied(self):
        bad=Mock(side_effect=RuntimeError('secret path'))
        result=self.make_port(runtime_factory=bad).start()
        self.assertEqual(result.code,'ONLINE_PORT_RUNTIME_FAILED')
        self.assertNotIn('secret',repr(result))
        self.assertFalse(self.make_port(runtime_factory=lambda:object()).start().ok)

    def test_cannot_start_twice_or_reuse_runtime(self):
        self.assertTrue(self.port.start().ok)
        self.assertFalse(self.port.start().ok)
        self.factory.assert_called_once()
        self.assertFalse(self.make_port().start().ok)

    def test_new_port_does_not_expose_raw_browser_or_submit(self):
        for name in ('page','context','evaluate','locator','submit','download','browser'):
            self.assertFalse(hasattr(self.port,name))

    def test_no_runner_or_store_mutations_and_no_external_side_effects(self):
        before=(self.root/'runs'/'online_runs.json').read_bytes()
        with patch.object(self.runs,'register',side_effect=AssertionError('register')), \
             patch.object(self.runs,'transition',side_effect=AssertionError('transition')), \
             patch('app.flow.engine.FlowEngine.tick',side_effect=AssertionError('engine')), \
             patch('app.flow.browser_session.BrowserSession.start',side_effect=AssertionError('browser')), \
             patch('socket.socket',side_effect=AssertionError('network')), \
             patch('subprocess.Popen',side_effect=AssertionError('process')):
            self.activate()
            self.assertTrue(self.port.fill_prompt(TEXT).ok)
            self.assertTrue(self.port.upload_references((ITEM,)).ok)
            self.assertTrue(self.port.close().ok)
        self.assertEqual((self.root/'runs'/'online_runs.json').read_bytes(),before)

    def test_each_missing_permission_denies_before_factory(self):
        for field in ('browser','network','login','prompt','upload'):
            with self.subTest(field=field),tempfile.TemporaryDirectory() as directory:
                from test_online_execution_barrier import make_test_domain
                approval_path=Path(directory).resolve()/'approval'
                barrier=make_test_domain(approval_path.parent,approval=approval_path)
                approvals=OnlineApprovalStore(approval_path)
                approvals.save(replace(self.grant,**{field:False}),expected_revision=0)
                runs=OnlineRunStore(approval_path.parent/'domain_run')
                runs.register(self.runs.get('job_1'))
                port=self.make_port(barrier=barrier,approval_store=approvals,run_store=runs)
                try: result=port.start()
                finally: port.close()
                self.assertEqual(result.code,'ONLINE_PERMISSION_DENIED')
        self.factory.assert_not_called()

    def test_generation_plan_never_creates_runtime(self):
        from app.flow.online_run_store import OnlineRunRecord
        self.approvals.save(replace(self.grant,revision=2,generation=True),expected_revision=1)
        plan=replace(self.plan,actions=('generation',))
        request=replace(self.request,actions=('generation',),expected_revision=2)
        denied=run_online_prepare(store=self.approvals,plan=plan,request=request,clock=lambda:NOW)
        self.assertEqual(denied.code,'ONLINE_COST_CONTROL_REQUIRED')
        self.runs.register(OnlineRunRecord(denied.plan_id,'generation_job',plan,'approval_1',2))
        port=self.make_port(job_id='generation_job',plan_id=denied.plan_id,plan=plan,request=request)
        self.assertEqual(port.start().code,'ONLINE_COST_CONTROL_REQUIRED')
        self.factory.assert_not_called()

    def test_browser_only_plan_cannot_grow_into_navigation(self):
        plan=replace(self.plan,actions=('browser',))
        request=replace(self.request,actions=('browser',),origins=(),prompt_sha256='',uploads=())
        prepared=run_online_prepare(store=self.approvals,run_store=self.runs,job_id='browser_job',
            plan=plan,request=request,clock=lambda:NOW)
        port=self.make_port(job_id='browser_job',plan_id=prepared.plan_id,plan=plan,request=request)
        self.assertTrue(port.start().ok)
        self.assertEqual(port.navigate('https://example.test').code,'ONLINE_PORT_ACTION_OUTSIDE_PLAN')
        self.assertEqual(self.runtime.requests,[])

    def test_changed_prepared_state_blocks_next_operation(self):
        self.activate()
        before=len(self.runtime.requests)
        self.runs.transition('job_1','submitted_unknown',expected_record_revision=1)
        self.assertEqual(self.port.fill_prompt(TEXT).code,'ONLINE_PORT_RECORD_MISMATCH')
        self.assertEqual(len(self.runtime.requests),before)
        self.assertTrue(self.runtime.closed)

    def test_corrupt_prepared_record_blocks_next_operation(self):
        self.activate()
        before=len(self.runtime.requests)
        (self.root/'runs'/'online_runs.json').write_text('corrupt')
        self.assertEqual(self.port.login_status().code,'ONLINE_PORT_RUN_STORE_INVALID')
        self.assertEqual(len(self.runtime.requests),before)
        self.assertTrue(self.runtime.closed)

    def test_preflight_before_factory_is_browser_scoped(self):
        original=OnlinePreflight.check
        calls=[]
        def check(gate,request):
            calls.append(request.actions)
            return original(gate,request)
        def factory():
            self.assertEqual(calls[-1],('browser',))
            return self.runtime
        with patch.object(OnlinePreflight,'check',check):
            port=self.make_port(runtime_factory=factory)
            self.assertTrue(port.start().ok)
            self.assertTrue(port.close().ok)

    def test_paths_and_bytes_are_not_upload_inputs(self):
        self.activate()
        before=len(self.runtime.requests)
        result=self.port.upload_references((Path('C:/not-read/fixture.png'),))
        self.assertEqual(result.code,'ONLINE_PORT_UPLOAD_INVALID')
        self.assertEqual(len(self.runtime.requests),before)


if __name__=='__main__':unittest.main()
