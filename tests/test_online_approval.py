import json
import unittest
from dataclasses import replace
from app.flow.online_approval import OnlineApproval, UploadEvidence, ApprovalError


def approval(**changes):
    fields = dict(approval_id='approval_1', service='google_flow', project_id='project_1',
                  task_key='a' * 64, session_id='session_1', revision=1,
                  valid_from='2026-12-09T00:00:00+00:00', expires_at='2026-12-10T00:00:00+00:00')
    fields.update(changes)
    return OnlineApproval(**fields)


class ApprovalTests(unittest.TestCase):
    def test_defaults_and_round_trip(self):
        item = approval()
        for name in item.PERMISSIONS:
            self.assertIs(getattr(item, name), False)
        self.assertEqual(OnlineApproval.from_json(item.to_json()), item)

    def test_strict_data(self):
        for fields in ({'revision': True}, {'schema_version': 2}, {'schema_version': True},
                       {'browser': 1}, {'task_key': 'bad'}, {'service': ''},
                       {'expires_at': '2026-12-08T00:00:00+00:00'}, {'uploads': []}):
            with self.subTest(fields=fields), self.assertRaises(ApprovalError): approval(**fields)
        data = approval().to_dict()
        for document in ({**data, 'unknown': True}, {k:v for k,v in data.items() if k != 'revision'}):
            with self.assertRaises(ApprovalError): OnlineApproval.from_dict(document)
        with self.assertRaises(ApprovalError): OnlineApproval.from_json('{"x":1,"x":2}')

    def test_upload_evidence(self):
        evidence = UploadEvidence('b' * 64, 10, 'image')
        self.assertEqual(OnlineApproval.from_json(approval(uploads=(evidence,)).to_json()).uploads, (evidence,))
        for args in [('bad', 1, 'image'), ('b'*64, True, 'image'), ('b'*64, 1, 'video')]:
            with self.assertRaises(ApprovalError): UploadEvidence(*args)

    def test_network_scope_is_origin_only(self):
        for origin in ('http://example.test', 'https://example.test/path', 'https://user@example.test', 'https://example.test?x=1'):
            with self.assertRaises(ApprovalError): approval(origins=(origin,))


if __name__ == '__main__': unittest.main()
