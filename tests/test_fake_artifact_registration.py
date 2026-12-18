"""Real FakeFlowAdapter output, then independent offline registration only."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from app.flow.fake_artifact_registration import register_completed_fake_job
from app.flow.artifact_registration import (
    RegistrationError, RegistrationEvidenceError, RegistrationBusy, RegistrationConflict,
)
from app.flow.artifact_store import ArtifactStore
from app.flow.engine import FlowEngine
from app.flow.fake_adapter import FakeFlowAdapter
from app.flow.models import TaskSpec, GenerationSettings, JobState
from app.flow.policy import PriceRule, DailyLimits, RunApproval, check_backend
from app.flow.state_store import StateStore
from app.planner.reel_plan import PROJECT_ROOT, JOBS_ROOT


NOW = datetime(2026, 12, 9, tzinfo=timezone.utc)


class FakeRegistrationTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name in ('socket.socket', 'socket.create_connection', 'socket.getaddrinfo',
                     'urllib.request.urlopen', 'app.flow.browser_session._start_runtime'):
            self.stack.enter_context(patch(name, side_effect=AssertionError('NO_NETWORK_OR_BROWSER')))
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(dir=JOBS_ROOT))).resolve()
        self.state = StateStore(self.root / 'state')
        self.adapter = FakeFlowAdapter(self.root / 'backend')
        task = TaskSpec('fake_registration_001', '2026-12-09', 1, 'a' * 64, ('b' * 64,),
                        GenerationSettings('fake-image-v1', 'image', outputs=2))
        self.state.register(task, now=NOW)
        approval = RunApproval(task.input_key, True, True, True, 'google_flow',
                               ('reference_upload', 'image_generation'), 'synthetic_only')
        engine = FlowEngine(self.state, self.adapter,
                            rules=[PriceRule('fake-image-v1', 'image', '2', source='synthetic_fixture')],
                            limits=DailyLimits(4, '10'), clock=lambda: NOW)
        self.job = engine.tick(task.job_id, approval)
        self.assertEqual(self.job.state, JobState.DOWNLOADED)
        self.path = PROJECT_ROOT / self.job.result_file_path
        self.raw = self.path.read_bytes()
        self.backend_path = self.adapter.backend.path
        self.store = ArtifactStore(project_root=PROJECT_ROOT, roots={'fake': self.root / 'state' / 'downloads'})
        self.job_before = deepcopy(self.job.to_dict())
        self.backend_before = self.backend_path.read_bytes()
        self.state_before = self.state.path.read_bytes()
        self.time_before = self.path.stat().st_mtime_ns
        # Setup uses the real adapter and engine. Registration must never invoke
        # these mutation paths, including on failures and retries.
        for name in ('download', 'generate_image', 'generate_video', 'get_generation_status'):
            self.stack.enter_context(patch.object(self.adapter, name, side_effect=AssertionError('NO_ADAPTER_REEXECUTION')))
        self.stack.enter_context(patch.object(self.adapter.backend, 'update', side_effect=AssertionError('NO_BACKEND_MUTATION')))
        self.stack.enter_context(patch.object(engine, 'tick', side_effect=AssertionError('NO_ENGINE_REEXECUTION')))

    def register(self, **changes):
        return register_completed_fake_job(**(dict(adapter=self.adapter, job=self.job,
            artifact_store=self.store, root_id='fake', project_root=PROJECT_ROOT) | changes))

    def assert_unchanged(self):
        self.assertEqual(self.job.to_dict(), self.job_before)
        self.assertEqual(self.backend_path.read_bytes(), self.backend_before)
        self.assertEqual(self.state.path.read_bytes(), self.state_before)
        self.assertEqual(self.path.read_bytes(), self.raw)
        self.assertEqual(self.path.stat().st_mtime_ns, self.time_before)

    def change_backend(self, callback):
        document = json.loads(self.backend_before)
        callback(document)
        self.backend_path.write_text(json.dumps(document), encoding='utf-8')

    def test_real_fake_download_then_registration_preserves_everything(self):
        result = self.register()
        self.assertTrue(result.registered)
        self.assertEqual(result.path, self.path)
        self.assertEqual(result.artifact.kind, 'fake_metadata')
        self.assertEqual(result.artifact.media_type, 'application/json')
        self.assertEqual(result.artifact.metadata['job_id'], self.job.task.job_id)
        self.assertEqual(result.artifact.asset_id, self.job.asset_id)
        self.assertEqual(result.artifact.operation_key, self.job.operation_key)
        self.assertEqual(self.store.load('fake', result.artifact.relative_path), result.artifact)
        self.assert_unchanged()

    def test_reviewed_job_is_supported_without_review_state_changes(self):
        self.state.review(self.job.task.job_id, user_confirmed=True, now=NOW)
        reviewed = self.state.get(self.job.task.job_id)
        before = reviewed.to_dict()
        result = self.register(job=reviewed)
        self.assertTrue(result.registered)
        self.assertEqual(reviewed.to_dict(), before)
        self.assertEqual(reviewed.state, JobState.REVIEWED)

    def test_incomplete_states_are_rejected(self):
        for state in JobState:
            if state in (JobState.DOWNLOADED, JobState.REVIEWED): continue
            job = deepcopy(self.job)
            job.state = state
            with self.subTest(state=state), self.assertRaises(RegistrationEvidenceError): self.register(job=job)
        self.assert_unchanged()

    def test_job_fields_are_validated(self):
        for field, value in (('asset_id', None), ('operation_key', ''), ('attempts', 0),
                             ('result_file_path', None)):
            job = deepcopy(self.job)
            setattr(job, field, value)
            with self.subTest(field=field), self.assertRaises(RegistrationEvidenceError): self.register(job=job)

    def test_backend_field_mismatches_are_rejected(self):
        for field, value in (('asset_id', 'different_asset'), ('input_key', 'c' * 64),
                             ('outputs', 1), ('outputs', True), ('outcome', 'failed')):
            self.change_backend(lambda data: data['operations'][self.job.operation_key].update({field: value}))
            before = self.backend_path.read_bytes()
            with self.subTest(field=field, value=value), self.assertRaises(RegistrationEvidenceError): self.register()
            self.assertEqual(self.backend_path.read_bytes(), before)
        self.assertEqual(self.path.read_bytes(), self.raw)

    def test_wrong_operation_and_duplicate_asset_are_rejected(self):
        self.change_backend(lambda data: data['operations'].__setitem__('other_operation', data['operations'].pop(self.job.operation_key)))
        with self.assertRaises(RegistrationEvidenceError): self.register()
        self.change_backend(lambda data: data['operations'].__setitem__('other_operation', deepcopy(data['operations'][self.job.operation_key])))
        with self.assertRaises(RegistrationEvidenceError): self.register()

    def test_missing_and_corrupt_backend_fail_closed(self):
        self.backend_path.unlink()
        with self.assertRaises(RegistrationEvidenceError): self.register()
        self.assertFalse(self.backend_path.exists())
        for raw in (b'{', b'[]', b'{}', b'\xff',
                    self.backend_before.replace(b'"simulation": true', b'"simulation": false')):
            self.backend_path.write_bytes(raw)
            with self.subTest(raw=raw[:30]), self.assertRaises(RegistrationEvidenceError): self.register()
            self.assertEqual(self.backend_path.read_bytes(), raw)

    def test_missing_operation_and_invalid_schema_are_rejected(self):
        for change in (lambda data: data.update(schema_version=2),
                       lambda data: data.update(schema_version=True),
                       lambda data: data.update(operations={}),
                       lambda data: data['operations'].update(other=None)):
            self.change_backend(change)
            with self.assertRaises(RegistrationEvidenceError): self.register()

    def test_result_tampering_is_not_used_as_expected_bytes(self):
        changed = json.loads(self.raw)
        changed['outputs'] = 99
        for raw in (json.dumps(changed).encode(), self.raw + b' ', b'{'):
            self.path.write_bytes(raw)
            with self.assertRaises(RegistrationEvidenceError): self.register()
            self.assertEqual(self.path.read_bytes(), raw)
        self.assertEqual(self.backend_path.read_bytes(), self.backend_before)

    def test_missing_result_is_not_regenerated(self):
        self.path.unlink()
        with self.assertRaises(RegistrationError): self.register()
        self.assertFalse(self.path.exists())

    def test_duplicate_registration_reuses_id_and_manifest(self):
        first = self.register()
        manifest = self.store.manifest_path('fake', first.artifact.relative_path)
        raw, mtime = manifest.read_bytes(), manifest.stat().st_mtime_ns
        second = self.register()
        self.assertEqual(first.artifact, second.artifact)
        self.assertEqual(manifest.read_bytes(), raw)
        self.assertEqual(manifest.stat().st_mtime_ns, mtime)
        self.assert_unchanged()

    def test_storage_failure_preserves_completion_and_retry_only_registers(self):
        with patch('app.flow.artifact_store.os.link', side_effect=OSError('synthetic manifest failure')):
            with self.assertRaises(RegistrationError): self.register()
        self.assert_unchanged()
        self.assertTrue(self.register().registered)
        self.assert_unchanged()

    def test_busy_and_conflict_remain_distinct(self):
        with self.store._locked('fake'):
            with self.assertRaises(RegistrationBusy): self.register()
        first = self.register()
        manifest = self.store.manifest_path('fake', first.artifact.relative_path)
        data = json.loads(manifest.read_text(encoding='utf-8'))
        data['producer'] = 'other_producer'
        manifest.write_text(json.dumps(data), encoding='utf-8')
        with self.assertRaises(RegistrationConflict): self.register()
        self.assert_unchanged()

    def test_bad_paths_and_root_ids_are_rejected(self):
        for value in ('../escape.json', '/absolute.json', 'C:/absolute.json',
                      '//server/share/result.json', self.job.result_file_path.replace('/', '\\')):
            job = deepcopy(self.job)
            job.result_file_path = value
            with self.subTest(value=value), self.assertRaises(RegistrationError): self.register(job=job)
        with self.assertRaises(RegistrationError): self.register(root_id='unknown')
        with self.assertRaises(RegistrationError): self.register(project_root=Path('relative'))
        with self.assertRaises(RegistrationError): self.register(project_root=None)
        self.assert_unchanged()

    def test_existing_fake_type_policy_is_preserved(self):
        class Subclass(FakeFlowAdapter): pass
        subclass = Subclass(self.root / 'other_backend')
        with self.assertRaises(RegistrationEvidenceError): self.register(adapter=subclass)
        check_backend(self.adapter, self.job.task)
        self.assert_unchanged()

    def test_personal_media_and_fake_like_object_are_rejected(self):
        job = deepcopy(self.job)
        object.__setattr__(job.task, 'contains_personal_media', True)
        with self.assertRaises(RegistrationEvidenceError): self.register(job=job)
        with self.assertRaises(RegistrationEvidenceError): self.register(adapter=object())

    def test_input_and_output_contract_reaches_existing_registration(self):
        import app.flow.fake_artifact_registration as module
        original = module.register_fake_result
        with patch.object(module, 'register_fake_result', wraps=original) as call:
            self.register()
        kwargs = call.call_args.kwargs
        self.assertEqual(kwargs['expected_json'], self.raw)
        self.assertEqual(kwargs['job_id'], self.job.task.job_id)
        self.assertEqual(kwargs['asset_id'], self.job.asset_id)
        self.assertEqual(kwargs['operation_key'], self.job.operation_key)

    def test_hardlinked_result_is_rejected(self):
        alias = self.path.parent / 'staging.json'
        os.link(self.path, alias)
        with self.assertRaises(RegistrationError): self.register()
        alias.unlink()
        self.assertTrue(self.register().registered)

    def test_concurrent_registration_can_retry_busy_without_download(self):
        barrier = threading.Barrier(2)
        def run(_):
            barrier.wait()
            try: return self.register()
            except RegistrationBusy: return None
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(run, range(2)))
        complete = [item for item in results if item is not None]
        self.assertTrue(complete)
        final = self.register()
        self.assertTrue(all(item.artifact == final.artifact for item in complete))
        self.assert_unchanged()

    def test_poll_delay_counter_is_not_a_download_completion_condition(self):
        # Fake.download checks outcome, not polls_remaining. The connector must
        # not introduce a new requirement to poll an already downloaded result.
        self.change_backend(lambda data: data['operations'][self.job.operation_key].update(polls_remaining=1))
        before = self.backend_path.read_bytes()
        self.assertTrue(self.register().registered)
        self.assertEqual(self.backend_path.read_bytes(), before)

    def test_invalid_job_label_is_rejected_without_filename_inference(self):
        job = deepcopy(self.job)
        object.__setattr__(job.task, 'job_id', '../invalid')
        with self.assertRaises(RegistrationEvidenceError): self.register(job=job)

    def test_duplicate_backend_json_keys_are_rejected(self):
        raw = self.backend_before.replace(b'"simulation": true', b'"simulation": true, "simulation": false')
        self.backend_path.write_bytes(raw)
        with self.assertRaises(RegistrationEvidenceError): self.register()
        self.assertEqual(self.backend_path.read_bytes(), raw)

    def test_result_outside_approved_root_is_rejected(self):
        job = deepcopy(self.job)
        job.result_file_path = self.backend_path.relative_to(PROJECT_ROOT).as_posix()
        with self.assertRaises(RegistrationError): self.register(job=job)
        self.assert_unchanged()

    def test_backend_path_cannot_be_redirected(self):
        original = self.adapter.backend.path
        self.adapter.backend.path = self.path
        try:
            with self.assertRaises(RegistrationError): self.register()
        finally:
            self.adapter.backend.path = original
        self.assert_unchanged()

    def test_symlink_paths_are_rejected(self):
        alias = self.path.parent / 'alias.json'
        try:
            alias.symlink_to(self.path)
        except OSError:
            import app.flow.artifact_store as module
            original = module._is_link
            with patch.object(module, '_is_link', side_effect=lambda p: p == self.path or original(p)):
                with self.assertRaises(RegistrationError): self.register()
        else:
            job = deepcopy(self.job)
            job.result_file_path = alias.relative_to(PROJECT_ROOT).as_posix()
            with self.assertRaises(RegistrationError): self.register(job=job)
        self.assert_unchanged()
