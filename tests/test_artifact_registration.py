"""Post-download registration only; synthetic files, no driver or transport."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from app.flow.artifact_registration import (
    register_fake_result, register_browser_result, register_offline_result,
    RegistrationError, RegistrationEvidenceError, RegistrationBusy, RegistrationConflict,
)
from app.flow.artifact_store import ArtifactStore
from app.flow.browser_port import RemoteOperation
from app.flow.offline_browser_port import FIXTURE_PNG, FIXTURE_SHA256, PROJECT_ID


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.base = Path(self.stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.project = self.base / 'project'
        self.root = self.project / 'downloads'
        self.root.mkdir(parents=True)
        self.store = ArtifactStore(project_root=self.project, roots={'results': self.root})
        self.path = self.root / 'result.fake_artifact.json'
        self.raw = (json.dumps({'kind': 'fake_flow_metadata_only', 'not_media': True,
                              'asset_id': 'asset_1', 'operation_key': 'operation_1', 'outputs': 1}, indent=2) + '\n').encode()
        self.path.write_bytes(self.raw)
        self.common = dict(store=self.store, root_id='results', result_path=self.path,
                           job_id='job_1', asset_id='asset_1', operation_key='operation_1')
        for name in ('socket.socket', 'socket.create_connection', 'socket.getaddrinfo',
                     'urllib.request.urlopen', 'app.flow.browser_session._start_runtime',
                     'app.flow.fake_adapter.FakeFlowAdapter.download',
                     'app.flow.fake_adapter.FakeFlowAdapter.generate_image',
                     'app.flow.browser_adapter.BrowserFlowAdapter.download',
                     'app.flow.browser_port.BrowserPort.submit',
                     'app.flow.offline_browser_port.OfflineBrowserPort.download',
                     'app.flow.offline_browser_port.OfflineBrowserPort.submit'):
            self.stack.enter_context(patch(name, side_effect=AssertionError('NO_DOWNLOAD_SUBMIT_BROWSER_NETWORK')))

    def fake(self, **changes):
        return register_fake_result(**(self.common | changes), expected_json=self.raw)

    def browser_data(self):
        path = self.root / 'fixture.png'
        path.write_bytes(FIXTURE_PNG)
        receipt = dict(operation_key='operation_1', asset_id='asset_1', state='downloaded',
                       manual_review_required=False, remote_job_id='remote_job_1',
                       artifact=dict(path=str(path), sha256=FIXTURE_SHA256, size_bytes=len(FIXTURE_PNG),
                                     width=9, height=16, media_type='image/png', decoded=True, offline=True))
        return self.common | {'result_path': path}, receipt

    def offline_data(self):
        local = self.base / 'sandbox_temp'
        local.mkdir()
        store = ArtifactStore(project_root=self.project, roots={}, sandbox_roots={'local': local})
        path = local / 'fixture.png'
        path.write_bytes(FIXTURE_PNG)
        job = 'offline_job_' + 'a' * 32
        asset = 'offline_asset_' + 'a' * 32
        operation = RemoteOperation('operation_1', 'b' * 64, PROJECT_ID, job, 'completed', asset)
        return (self.common | dict(store=store, root_id='local', result_path=path, asset_id=asset), operation)

    def test_fake_preserves_original_file_and_returns_completion(self):
        before = self.path.stat()
        result = self.fake()
        self.assertTrue(result.registered)
        self.assertEqual(result.path, self.path)
        self.assertEqual(self.path.name, 'result.fake_artifact.json')
        self.assertEqual(self.path.read_bytes(), self.raw)
        self.assertEqual(self.path.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(result.artifact.kind, 'fake_metadata')
        self.assertEqual(result.artifact.media_type, 'application/json')
        self.assertEqual(self.store.load('results', result.artifact.relative_path), result.artifact)

    def test_browser_receipt_matches_file_and_is_detached(self):
        args, receipt = self.browser_data()
        path = args['result_path']
        before = path.stat().st_mtime_ns
        result = register_browser_result(**args, receipt=receipt)
        self.assertEqual(path.read_bytes(), FIXTURE_PNG)
        self.assertEqual(path.stat().st_mtime_ns, before)
        self.assertEqual(result.artifact.kind, 'synthetic_fixture')
        self.assertEqual(result.artifact.media_type, 'image/png')
        self.assertTrue(result.artifact.verification['decoded'])
        receipt['artifact']['width'] = 1
        self.assertEqual(result.artifact.metadata['width'], 9)

    def test_browser_remote_id_preserves_existing_nonempty_string_contract(self):
        args, receipt = self.browser_data()
        remote_id = 'offline:fixture/job/' + 'x' * 256
        receipt['remote_job_id'] = remote_id
        result = register_browser_result(**args, receipt=receipt)
        self.assertEqual(result.artifact.metadata['remote_job_id'], remote_id)
        for invalid in ('', None, 123):
            with self.assertRaises(RegistrationEvidenceError):
                register_browser_result(**args, receipt=receipt | {'remote_job_id': invalid})

    def test_offline_fixed_hash_and_classification(self):
        args, operation = self.offline_data()
        result = register_offline_result(**args, operation=operation, fixture_sha256=FIXTURE_SHA256)
        self.assertEqual(result.artifact.sha256, FIXTURE_SHA256)
        self.assertEqual(result.artifact.kind, 'synthetic_fixture')
        self.assertNotIn('decoded', result.artifact.verification)
        self.assertNotEqual(result.artifact.kind, self.fake().artifact.kind)
        for digest in ('0' * 64, None):
            with self.assertRaises(RegistrationEvidenceError):
                register_offline_result(**args, operation=operation, fixture_sha256=digest)

    def test_fake_evidence_must_match_bytes_and_identity(self):
        for expected in (None, b'{}', self.raw + b' ', self.raw.replace(b'asset_1', b'asset_2')):
            with self.subTest(expected=expected), self.assertRaises(RegistrationEvidenceError):
                register_fake_result(**self.common, expected_json=expected)
        for changes in ({'asset_id': 'other'}, {'operation_key': 'other'}):
            with self.assertRaises(RegistrationEvidenceError): self.fake(**changes)
        self.path.write_bytes(b'tampered')
        with self.assertRaises(RegistrationEvidenceError): self.fake()

    def test_fake_requires_real_metadata_shape(self):
        document = json.loads(self.raw)
        for changes in ({'not_media': False}, {'outputs': True}, {'kind': 'image'}):
            raw = json.dumps(document | changes).encode()
            self.path.write_bytes(raw)
            with self.assertRaises(RegistrationEvidenceError):
                register_fake_result(**self.common, expected_json=raw)

    def test_browser_rejects_missing_or_inconsistent_evidence(self):
        args, receipt = self.browser_data()
        for changes in ({'sha256': '0' * 64}, {'size_bytes': 1}, {'decoded': False}, {'offline': False},
                        {'width': True}, {'width': 1}, {'height': 1},
                        {'media_type': 'video/mp4'}, {'path': str(self.path)}):
            changed = receipt | {'artifact': receipt['artifact'] | changes}
            with self.subTest(changes=changes), self.assertRaises(RegistrationEvidenceError):
                register_browser_result(**args, receipt=changed)
        for changes in ({'state': 'completed'}, {'manual_review_required': True},
                        {'operation_key': 'other'}, {'asset_id': 'other'}, {'artifact': None}):
            with self.assertRaises(RegistrationEvidenceError): register_browser_result(**args, receipt=receipt | changes)
        with self.assertRaises(RegistrationEvidenceError): register_browser_result(**args, receipt=None)

    def test_offline_rejects_unconfirmed_or_wrong_job(self):
        args, operation = self.offline_data()
        for changes in ({'status': 'generating'}, {'operation_key': 'other'}, {'asset_id': 'other'},
                        {'remote_job_id': 'wrong'}, {'project_id': 'other'}, {'input_key': 'invalid'}):
            with self.assertRaises(RegistrationEvidenceError):
                register_offline_result(**args, operation=replace(operation, **changes), fixture_sha256=FIXTURE_SHA256)
        args['result_path'].write_bytes(b'changed')
        with self.assertRaises(RegistrationEvidenceError):
            register_offline_result(**args, operation=operation, fixture_sha256=FIXTURE_SHA256)

    def test_same_retry_identity_and_metadata_without_download(self):
        first = self.fake()
        second = self.fake()
        self.assertEqual(first.artifact, second.artifact)
        self.assertTrue(second.registered)

    def test_distinct_jobs_paths_and_physical_roots_have_distinct_ids(self):
        first = self.fake().artifact.artifact_id
        ids = {first}
        for name, changes in [('job', {'job_id': 'job_2'}), ('path', {})]:
            path = self.root / (name + '.json')
            path.write_bytes(self.raw)
            ids.add(self.fake(result_path=path, **changes).artifact.artifact_id)
        other = self.project / 'other'
        other.mkdir()
        path = other / self.path.name
        path.write_bytes(self.raw)
        store = ArtifactStore(project_root=self.project, roots={'results': other})
        ids.add(self.fake(store=store, result_path=path).artifact.artifact_id)
        self.assertEqual(len(ids), 4)

    def test_registration_failure_preserves_file_and_retry_only_registers(self):
        before = self.path.stat().st_mtime_ns
        with patch('app.flow.artifact_store.os.link', side_effect=OSError('synthetic failure')):
            with self.assertRaises(RegistrationError): self.fake()
        self.assertEqual(self.path.read_bytes(), self.raw)
        self.assertEqual(self.path.stat().st_mtime_ns, before)
        self.assertTrue(self.fake().registered)

    def test_missing_file_is_not_created_from_evidence(self):
        self.path.unlink()
        with self.assertRaises(RegistrationError): self.fake()
        self.assertFalse(self.path.exists())

    def test_hardlink_blocks_registration_until_staging_link_removed(self):
        stage = self.root / 'temporary.json'
        os.link(self.path, stage)
        with self.assertRaises(RegistrationError): self.fake()
        stage.unlink()
        self.assertTrue(self.fake().registered)

    def test_unapproved_paths_and_roots(self):
        for changes in ({'root_id': 'unknown'}, {'result_path': Path('relative.json')},
                        {'result_path': self.root / '..' / 'outside.json'},
                        {'result_path': self.base / 'outside.json'},
                        {'result_path': Path('//server/share/a.json')}):
            with self.subTest(changes=changes), self.assertRaises(RegistrationError): self.fake(**changes)

    def test_busy_is_distinct_from_immutable_conflict(self):
        with self.store._locked('results'):
            with self.assertRaises(RegistrationBusy): self.fake()
        self.fake()
        with self.assertRaises(RegistrationConflict): self.fake(job_id='changed_job')
        self.assertFalse(issubclass(RegistrationBusy, RegistrationConflict))
        self.assertFalse(issubclass(RegistrationConflict, RegistrationBusy))

    def test_concurrent_same_file_registration_can_retry_busy(self):
        barrier = threading.Barrier(2)
        def register():
            barrier.wait()
            try: return self.fake()
            except RegistrationBusy: return None
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: register(), range(2)))
        completed = [result for result in results if result is not None]
        self.assertTrue(completed)
        final = self.fake()
        self.assertTrue(all(result.artifact == final.artifact for result in completed))

    def test_return_does_not_expose_unapproved_receipt_fields(self):
        args, receipt = self.browser_data()
        receipt['ignored_field'] = 'not copied'
        result = register_browser_result(**args, receipt=receipt)
        self.assertNotIn('ignored_field', result.artifact.to_json())

    def test_all_identity_components_distinguish_same_file_registration(self):
        identities = set()
        cases = ({}, {'job_id': 'other_job'}, {'asset_id': 'other_asset'},
                 {'operation_key': 'other_operation'})
        for changes in cases:
            args = self.common | changes
            document = json.loads(self.raw) | {'asset_id': args['asset_id'], 'operation_key': args['operation_key']}
            raw = (json.dumps(document, indent=2) + '\n').encode()
            self.path.write_bytes(raw)
            result = register_fake_result(**args, expected_json=raw)
            identities.add(result.artifact.artifact_id)
            self.store.manifest_path('results', result.artifact.relative_path).unlink()
        self.assertEqual(len(identities), 4)
        self.path.write_bytes(self.raw)
        other_id_store = ArtifactStore(project_root=self.project, roots={'other_id': self.root})
        result = self.fake(store=other_id_store, root_id='other_id')
        self.assertNotIn(result.artifact.artifact_id, identities)

    def test_missing_path_argument_is_registration_error(self):
        with self.assertRaises(RegistrationError): self.fake(result_path=None)

    def test_browser_file_tampering_is_not_registered_as_new_truth(self):
        args, receipt = self.browser_data()
        args['result_path'].write_bytes(FIXTURE_PNG[:-1] + b'x')
        with self.assertRaises(RegistrationEvidenceError): register_browser_result(**args, receipt=receipt)

    @unittest.skipUnless(os.name == 'nt', 'Windows case semantics')
    def test_windows_case_alias_reuses_identity(self):
        first = self.fake()
        second = self.fake(result_path=Path(str(self.path).upper()))
        self.assertEqual(first.artifact, second.artifact)

    @unittest.skipUnless(os.name == 'nt', 'Windows open-handle protection')
    def test_result_cannot_disappear_during_store_adoption(self):
        def remove_during_publish(*args):
            self.path.unlink()
            raise AssertionError('Windows should deny deleting an open result')
        with patch.object(self.store, 'publish', side_effect=remove_during_publish):
            with self.assertRaises(RegistrationError): self.fake()
        self.assertEqual(self.path.read_bytes(), self.raw)

    def test_missing_evidence_is_rejected_for_every_source(self):
        args, operation = self.offline_data()
        with self.assertRaises(RegistrationEvidenceError):
            register_offline_result(**args, operation=None, fixture_sha256=FIXTURE_SHA256)
        args, receipt = self.browser_data()
        for key in ('sha256', 'size_bytes', 'decoded', 'path'):
            changed = receipt | {'artifact': {k: v for k, v in receipt['artifact'].items() if k != key}}
            with self.assertRaises(RegistrationEvidenceError): register_browser_result(**args, receipt=changed)

    def test_symbolic_link_path_is_never_adopted(self):
        alias = self.root / 'alias.json'
        try:
            alias.symlink_to(self.path)
        except OSError:
            import app.flow.artifact_store as module
            original = module._is_link
            with patch.object(module, '_is_link', side_effect=lambda p: p == self.path or original(p)):
                with self.assertRaises(RegistrationError): self.fake()
        else:
            with self.assertRaises(RegistrationError): self.fake(result_path=alias)
