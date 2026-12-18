"""Preflight uses synthetic digests and isolated stores, never external services."""
import concurrent.futures
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.flow.online_approval import OnlineApproval, UploadEvidence
from app.flow.online_approval_store import OnlineApprovalStore
from app.flow.online_preflight import OnlinePreflight, PreflightRequest, PreflightInputError
from app.flow.state_store import file_lock


NOW = datetime(2026, 12, 9, 12, tzinfo=timezone.utc)
UPLOAD = UploadEvidence('b' * 64, 10, 'image')


def approval(**changes):
    data = dict(approval_id='approved_1', service='google_flow', project_id='project_1',
                task_key='a' * 64, session_id='session_1', revision=1,
                valid_from='2026-12-09T00:00:00+00:00', expires_at='2026-12-10T00:00:00+00:00',
                browser=True, network=True, login=True, prompt=True, upload=True,
                generation=True, download=True, origins=('https://example.test',),
                prompt_sha256='c' * 64, uploads=(UPLOAD,), root_ids=('local',))
    data.update(changes)
    return OnlineApproval(**data)


def request(**changes):
    data = dict(approval_id='approved_1', expected_revision=1, service='google_flow',
                project_id='project_1', task_key='a' * 64, session_id='session_1',
                actions=('prompt',), origins=('https://example.test',), prompt_sha256='c' * 64)
    data.update(changes)
    return PreflightRequest(**data)


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        from test_online_execution_barrier import make_test_domain
        self.root = Path(self.temp.name).resolve()/'approval'
        make_test_domain(self.root.parent,approval=self.root)
        self.store = OnlineApprovalStore(self.root)
        self.store.save(approval(), expected_revision=0)
        self.preflight = OnlinePreflight(self.store, clock=lambda: NOW)

    def test_success_and_store_is_unchanged(self):
        before = (self.root / 'approvals.json').read_bytes()
        result = self.preflight.check(request())
        self.assertTrue(result.allowed)
        self.assertEqual(result.code, 'ONLINE_PREFLIGHT_OK')
        self.assertEqual(result.revision, 1)
        self.assertEqual(result.checked_permissions, ('browser', 'network', 'login', 'prompt'))
        self.assertEqual((self.root / 'approvals.json').read_bytes(), before)
        self.assertFalse(result.retryable)

    def test_every_required_permission_is_checked(self):
        for field in ('browser', 'network', 'login', 'prompt'):
            with self.subTest(field=field):
                latest = self.store.load('approved_1')
                item = replace(approval(), revision=latest.revision + 1, **{field: False})
                self.store.save(item, expected_revision=latest.revision)
                result = self.preflight.check(request(expected_revision=item.revision))
                self.assertFalse(result.allowed)
                self.assertEqual(result.code, 'ONLINE_PERMISSION_DENIED')

    def test_revocation_and_revision_are_reloaded(self):
        self.assertTrue(self.preflight.check(request()).allowed)
        self.store.revoke('approved_1', expected_revision=1)
        stale = self.preflight.check(request())
        self.assertFalse(stale.allowed)
        latest = self.preflight.check(request(expected_revision=2))
        self.assertEqual(latest.code, 'ONLINE_APPROVAL_REVOKED')

    def test_revision_mismatch(self):
        self.assertEqual(self.preflight.check(request(expected_revision=2)).code, 'ONLINE_REVISION_MISMATCH')

    def test_expired_and_not_yet_valid(self):
        for now in (datetime(2026,12,8,tzinfo=timezone.utc), datetime(2026,12,10,tzinfo=timezone.utc)):
            result = OnlinePreflight(self.store, clock=lambda: now).check(request())
            self.assertEqual(result.code, 'ONLINE_APPROVAL_EXPIRED')

    def test_all_identity_scopes(self):
        for field, value in [('service','other'), ('project_id','other'), ('task_key','d'*64), ('session_id','other')]:
            with self.subTest(field=field):
                self.assertEqual(self.preflight.check(request(**{field:value})).code, 'ONLINE_SCOPE_MISMATCH')

    def test_prompt_tampering(self):
        self.assertEqual(self.preflight.check(request(prompt_sha256='d'*64)).code, 'ONLINE_PROMPT_MISMATCH')

    def test_upload_evidence_and_permission(self):
        item = request(actions=('upload',), uploads=(UPLOAD,), prompt_sha256='')
        self.assertTrue(self.preflight.check(item).allowed)
        for evidence in (replace(UPLOAD,sha256='d'*64), replace(UPLOAD,size_bytes=11), replace(UPLOAD,kind='audio')):
            with self.subTest(evidence=evidence):
                self.assertEqual(self.preflight.check(replace(item,uploads=(evidence,))).code, 'ONLINE_UPLOAD_MISMATCH')

    def test_missing_approval(self):
        result = self.preflight.check(request(approval_id='missing'))
        self.assertEqual(result.code, 'ONLINE_APPROVAL_NOT_FOUND')
        self.assertFalse(result.allowed)

    def test_generation_never_passes(self):
        for actions in (('generation',), ('browser','generation'), ('generation','upload')):
            result = self.preflight.check(request(actions=actions, uploads=(UPLOAD,)))
            self.assertFalse(result.allowed)
            self.assertEqual(result.code, 'ONLINE_COST_CONTROL_REQUIRED')

    def test_multiple_actions_and_storage_scope(self):
        self.assertTrue(self.preflight.check(request(actions=('prompt','download'), root_id='local')).allowed)
        self.assertEqual(self.preflight.check(request(actions=('download',),root_id='other')).code,'ONLINE_STORAGE_DENIED')

    def test_all_origins_are_checked(self):
        result=self.preflight.check(request(origins=('https://example.test','https://evil.test')))
        self.assertEqual(result.code,'ONLINE_ORIGIN_DENIED')

    def test_extra_payload_cannot_hide_behind_browser_action(self):
        item=request(actions=('browser',),prompt_sha256='d'*64)
        result=self.preflight.check(item)
        self.assertFalse(result.allowed)
        self.assertEqual(result.code,'ONLINE_PROMPT_MISMATCH')

    def test_invalid_request_data(self):
        for changes in ({'actions':()}, {'actions':('unknown',)}, {'actions':['browser']},
                        {'expected_revision':True}, {'uploads':[]}, {'prompt_sha256':'bad'},
                        {'actions':('browser','browser')}, {'origins':['https://example.test']}):
            with self.subTest(changes=changes), self.assertRaises(PreflightInputError): request(**changes)
        self.assertEqual(self.preflight.check(None).code,'ONLINE_PREFLIGHT_INVALID_REQUEST')

    def test_missing_action_evidence_fails_closed(self):
        for changes in ({'origins':()}, {'prompt_sha256':''}, {'actions':('upload',),'uploads':()},
                        {'actions':('download',),'root_id':''}):
            with self.subTest(changes=changes):
                self.assertFalse(self.preflight.check(request(**changes)).allowed)

    def test_busy_is_returned_without_retry(self):
        with file_lock(self.root/'approvals.lock',root=self.root):
            result=self.preflight.check(request())
        self.assertEqual(result.code,'ONLINE_APPROVAL_STORE_BUSY')
        self.assertTrue(result.retryable)
        self.assertFalse(result.allowed)

    def test_corrupt_store_does_not_expose_raw_error(self):
        (self.root/'approvals.json').write_text('secret-invalid-json')
        result=self.preflight.check(request())
        self.assertEqual(result.code,'ONLINE_APPROVAL_STORE_INVALID')
        self.assertNotIn('secret',repr(result))

    def test_parallel_checks_return_valid_snapshot_or_busy(self):
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            results=list(pool.map(lambda _:self.preflight.check(request()),range(12)))
        self.assertTrue(any(x.allowed for x in results))
        self.assertTrue(all(x.code in ('ONLINE_PREFLIGHT_OK','ONLINE_APPROVAL_STORE_BUSY') for x in results))

    def test_committed_revision_update_prevents_cached_success(self):
        self.assertTrue(self.preflight.check(request()).allowed)
        self.store.save(replace(approval(),revision=2,prompt=False),expected_revision=1)
        self.assertEqual(self.preflight.check(request()).code,'ONLINE_REVISION_MISMATCH')
        self.assertEqual(self.preflight.check(request(expected_revision=2)).code,'ONLINE_PERMISSION_DENIED')

    def test_snapshot_is_not_a_future_execution_lease(self):
        result=self.preflight.check(request())
        self.store.revoke('approved_1',expected_revision=1)
        self.assertTrue(result.allowed)
        self.assertFalse(self.preflight.check(request(expected_revision=2)).allowed)

    def test_fake_paths_and_side_effects_are_not_called(self):
        with patch('app.flow.engine.FlowEngine.tick',side_effect=AssertionError('engine')), \
             patch('app.flow.fake_adapter.FakeFlowAdapter.download',side_effect=AssertionError('download')), \
             patch('app.flow.browser_session.BrowserSession.start',side_effect=AssertionError('browser')), \
             patch('socket.socket',side_effect=AssertionError('network')), \
             patch('subprocess.Popen',side_effect=AssertionError('process')):
            self.assertTrue(self.preflight.check(request()).allowed)

    def test_clock_is_evaluated_after_store_read(self):
        calls=[]
        original=self.store.load
        def load(*args,**kwargs): calls.append('load'); return original(*args,**kwargs)
        def clock(): calls.append('clock'); return NOW
        with patch.object(self.store,'load',side_effect=load):
            self.assertTrue(OnlinePreflight(self.store,clock=clock).check(request()).allowed)
        self.assertEqual(calls,['load','clock'])

    def test_browser_only_does_not_require_unrequested_permissions(self):
        self.store.save(replace(approval(),revision=2,network=False,login=False,prompt=False,
                                upload=False,generation=False,download=False),expected_revision=1)
        result=self.preflight.check(request(expected_revision=2,actions=('browser',),origins=(),prompt_sha256=''))
        self.assertTrue(result.allowed)
        self.assertEqual(result.checked_permissions,('browser',))

    def test_each_action_adds_its_prerequisites(self):
        for action,scopes,required in (
            ('network',{},('browser','network')),
            ('login',{},('browser','network','login')),
            ('upload',{'uploads':(UPLOAD,)},('browser','network','login','upload')),
            ('download',{'root_id':'local'},('browser','network','login','download'))):
            result=self.preflight.check(request(actions=(action,),prompt_sha256='',**scopes))
            self.assertTrue(result.allowed)
            self.assertEqual(result.checked_permissions,required)

    def test_independent_generation_gate_survives_policy_change(self):
        with patch('app.flow.online_preflight.OnlinePolicy.require',return_value=None):
            result=self.preflight.check(request(actions=('generation',)))
        self.assertFalse(result.allowed)
        self.assertEqual(result.code,'ONLINE_COST_CONTROL_REQUIRED')

    def test_no_auto_retry_on_busy_or_invalid_store(self):
        from app.flow.state_store import StoreBusy
        from app.flow.online_approval_store import ApprovalStoreError
        for error,code in ((StoreBusy('sensitive detail'),'ONLINE_APPROVAL_STORE_BUSY'),
                           (ApprovalStoreError('sensitive detail'),'ONLINE_APPROVAL_STORE_INVALID')):
            with patch.object(self.store,'load',side_effect=error) as load:
                result=self.preflight.check(request())
            self.assertEqual(result.code,code)
            self.assertEqual(load.call_count,1)

    def test_clock_errors_fail_closed(self):
        for clock in (lambda:None, lambda:datetime(2026,12,9), lambda:(_ for _ in ()).throw(RuntimeError('secret'))):
            result=OnlinePreflight(self.store,clock=clock).check(request())
            self.assertFalse(result.allowed)
            self.assertEqual(result.code,'ONLINE_CLOCK_INVALID')


if __name__ == '__main__': unittest.main()
