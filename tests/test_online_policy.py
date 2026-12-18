import unittest
from dataclasses import replace
from datetime import datetime, timezone
from app.flow.online_approval import UploadEvidence
from app.flow.online_policy import OnlinePolicy, OnlinePolicyDenied
from test_online_approval import approval


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.policy = OnlinePolicy()
        self.context = dict(service='google_flow', project_id='project_1', task_key='a'*64,
                            session_id='session_1', revision=1,
                            now=datetime(2026,12,9,12,tzinfo=timezone.utc))

    def test_each_permission_is_independent(self):
        for action in approval().PERMISSIONS:
            with self.subTest(action=action), self.assertRaises(OnlinePolicyDenied):
                self.policy.require(approval(), action, **self.context)
        self.policy.require(approval(browser=True), 'browser', **self.context)
        with self.assertRaises(OnlinePolicyDenied):
            self.policy.require(approval(browser=True), 'network', origin='https://example.test', **self.context)

    def test_expiry_revocation_revision_and_scopes(self):
        for changes in ({'revoked':True}, {'revision':2}, {'service':'other'}, {'project_id':'other'},
                        {'session_id':'other'}, {'task_key':'b'*64}, {'expires_at':'2026-12-09T01:00:00+00:00'},
                        {'valid_from':'2026-12-09T13:00:00+00:00'}):
            with self.subTest(changes=changes), self.assertRaises(OnlinePolicyDenied):
                self.policy.require(approval(browser=True, **changes), 'browser', **self.context)

    def test_specific_scopes(self):
        evidence=UploadEvidence('b'*64,10,'audio')
        item=approval(network=True, login=True, prompt=True, upload=True, download=True,
                      origins=('https://example.test',), prompt_sha256='c'*64, uploads=(evidence,), root_ids=('local',))
        for action, scope in [('network',dict(origin='https://example.test')), ('login',{}),
                              ('prompt',dict(prompt_sha256='c'*64)), ('upload',dict(uploads=(evidence,))),
                              ('download',dict(root_id='local'))]:
            self.policy.require(item,action,**scope,**self.context)
        for action, scope in [('network',dict(origin='https://evil.test')), ('prompt',dict(prompt_sha256='d'*64)),
                              ('upload',dict(uploads=(UploadEvidence('b'*64,11,'audio'),))),
                              ('upload',dict(uploads=(UploadEvidence('d'*64,10,'audio'),))),
                              ('upload',dict(uploads=(UploadEvidence('b'*64,10,'image'),))),
                              ('download',dict(root_id='other'))]:
            with self.subTest(action=action,scope=scope), self.assertRaises(OnlinePolicyDenied):
                self.policy.require(item,action,**scope,**self.context)

    def test_generation_remains_blocked_without_budget(self):
        with self.assertRaisesRegex(OnlinePolicyDenied,'ONLINE_COST_CONTROL_REQUIRED'):
            self.policy.require(approval(generation=True),'generation',**self.context)

    def test_unknown_and_missing_data_fail_closed(self):
        for item,action in [(None,'browser'),(approval(browser=True),'unknown')]:
            with self.assertRaises(OnlinePolicyDenied): self.policy.require(item,action,**self.context)
        with self.assertRaises(OnlinePolicyDenied):
            self.policy.require(approval(prompt=True),'prompt',**self.context)

    def test_fake_model_is_not_online_approval(self):
        from app.flow.policy import RunApproval
        with self.assertRaises(OnlinePolicyDenied): self.policy.require(RunApproval(),'browser',**self.context)

    def test_no_permission_implies_other_permissions(self):
        item=approval(browser=True,network=True,login=True,prompt=True,upload=True,generation=True,download=True,
                      origins=('https://example.test',),prompt_sha256='c'*64,
                      uploads=(UploadEvidence('b'*64,10,'image'),),root_ids=('local',))
        scopes={'network':{'origin':'https://example.test'},'prompt':{'prompt_sha256':'c'*64},
                'upload':{'uploads':item.uploads},'download':{'root_id':'local'}}
        for action in item.PERMISSIONS:
            with self.subTest(action=action),self.assertRaisesRegex(OnlinePolicyDenied,'ONLINE_PERMISSION_DENIED'):
                self.policy.require(replace(item,**{action:False}),action,**scopes.get(action,{}),**self.context)

    def test_expiration_boundary_and_invalid_revision(self):
        context={**self.context,'now':datetime(2026,12,10,tzinfo=timezone.utc)}
        with self.assertRaisesRegex(OnlinePolicyDenied,'ONLINE_APPROVAL_EXPIRED'):
            self.policy.require(approval(browser=True),'browser',**context)
        for revision in (True,'1',None):
            with self.assertRaises(OnlinePolicyDenied):
                self.policy.require(approval(browser=True),'browser',**{**self.context,'revision':revision})


if __name__ == '__main__': unittest.main()
