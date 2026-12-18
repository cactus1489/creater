"""Completed local-mock pipeline fixtures; post-registration never runs work."""

from contextlib import ExitStack, redirect_stdout
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timezone, timedelta
from io import StringIO
import json
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

import test_reel_pipeline as fixtures
from app.pipeline import state_store as pipeline_state
from app.pipeline.runner import run, resume
from app.pipeline.state_store import PipelineStore
from app.pipeline.fake_orchestrator import (
    register_completed_pipeline, PipelineRegistrationError, ROOT_ID, main,
)
from app.flow.artifact_store import ArtifactStore
from app.flow.artifact_registration import RegistrationError, RegistrationBusy, RegistrationConflict
from app.editor.local_reel import PROJECT_ROOT


class FakePipelineOrchestratorTests(unittest.TestCase):
    start = fixtures.PipelineTests.start
    tearDown = fixtures.PipelineTests.tearDown

    def setUp(self):
        fixtures.PipelineTests.setUp(self)
        self.assertEqual(self.start('selected')['status'], 'completed')
        self.store = PipelineStore('selected')
        self.flow_path = self.store.child('flow_results.json')
        self.flow = json.loads(self.flow_path.read_bytes())
        self.selected = [row['job_id'] for row in self.flow['jobs']]
        self.before = self.snapshot()

    def snapshot(self):
        return {path: (path.read_bytes(), path.stat().st_mtime_ns)
                for root in (pipeline_state.RUNS_ROOT, pipeline_state.RENDERS_ROOT)
                for path in root.rglob('*') if path.is_file()}

    def assert_preserved(self, before=None):
        for path, value in (self.before if before is None else before).items():
            self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), value, str(path))

    def guards(self):
        stack = ExitStack()
        for name in ('app.flow.engine.FlowEngine.__init__', 'app.flow.engine.FlowEngine.tick',
                     'app.flow.fake_adapter.FakeFlowAdapter.generate_image',
                     'app.flow.fake_adapter.FakeFlowAdapter.generate_video',
                     'app.flow.fake_adapter.FakeFlowAdapter.download',
                     'app.flow.fake_adapter.FakeFlowAdapter.get_generation_status',
                     'app.flow.fake_adapter.FakeFlowAdapter.register_references',
                     'app.flow.state_store.StateStore.register', 'app.flow.state_store.StateStore.update',
                     'app.flow.state_store.JSONLedger.update', 'app.pipeline.runner.run',
                     'app.pipeline.runner.resume', 'app.pipeline.stages.execute',
                     'app.flow.browser_session._start_runtime'):
            stack.enter_context(patch(name, side_effect=AssertionError('REGISTRATION_ONLY')))
        return stack

    def register(self, run_id='selected'):
        with self.guards(): return register_completed_pipeline(run_id)

    def artifacts(self):
        return ArtifactStore(project_root=PROJECT_ROOT,
            roots={ROOT_ID: self.store.flow_root / 'state' / 'downloads'})

    def manifests(self):
        return list((self.store.flow_root / 'state/downloads/.artifacts/manifests').glob('*.json'))

    def test_completed_pipeline_registers_five_real_flow_results(self):
        result = self.register()
        self.assertTrue(result.registered)
        self.assertEqual(result.pipeline_status, 'completed')
        self.assertEqual(result.registration_status, 'completed')
        self.assertEqual(len(result.registrations), 5)
        self.assertEqual({item.artifact.metadata['job_id'] for item in result.registrations}, set(self.selected))
        self.assertTrue(all(item.artifact.kind == 'fake_metadata' for item in result.registrations))
        self.assertEqual(len(self.manifests()), 5)
        self.assert_preserved()

    def test_runner_contract_is_explicit_registration_only_and_unapproved(self):
        import app.pipeline.fake_orchestrator as module
        original = module.run_fake_job_once
        with patch.object(module, 'run_fake_job_once', wraps=original) as calls:
            self.assertTrue(self.register().registered)
        self.assertEqual(calls.call_count, 5)
        for call in calls.call_args_list:
            self.assertIs(call.kwargs['start'], False)
            self.assertFalse(call.kwargs['approval'].generation_approved)
            self.assertFalse(call.kwargs['approval'].upload_consent_approved)
            self.assertEqual(call.kwargs['root_id'], ROOT_ID)

    def test_other_run_jobs_in_shared_ledger_are_not_registered(self):
        with patch('app.flow.engine.datetime', wraps=datetime) as clock:
            clock.now.return_value = datetime.now(timezone.utc) + timedelta(days=2)
            other = run('other', '아침의 작은 준비 습관', 20, ffmpeg=sys.executable, ffprobe=sys.executable)
        self.assertEqual(other['status'], 'completed')
        other_rows = json.loads(PipelineStore('other').child('flow_results.json').read_bytes())['jobs']
        foreign = {row['job_id'] for row in other_rows} - set(self.selected)
        self.assertTrue(foreign)
        before = self.snapshot()
        result = self.register()
        ids = {item.artifact.metadata['job_id'] for item in result.registrations}
        self.assertEqual(ids, set(self.selected))
        self.assertFalse(ids & foreign)
        self.assert_preserved(before)

    def test_shared_jobs_across_runs_reuse_root_and_artifacts(self):
        self.assertEqual(self.start('same_inputs')['status'], 'completed')
        first = self.register()
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in self.manifests()}
        second = self.register('same_inputs')
        self.assertEqual([x.artifact.artifact_id for x in first.registrations],
                         [x.artifact.artifact_id for x in second.registrations])
        self.assertEqual(len(self.manifests()), 5)
        for path, value in before.items(): self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), value)
        self.assertTrue(all('run_id' not in item.artifact.metadata for item in second.registrations))

    def test_repeat_registration_reuses_manifest_bytes_and_mtime(self):
        first = self.register()
        before = self.snapshot()
        second = self.register()
        self.assertEqual(first.registrations, second.registrations)
        self.assert_preserved(before)

    def test_incomplete_pipeline_rejected_before_registration(self):
        state = json.loads(self.store.path.read_bytes())
        state['status'] = 'waiting'
        self.store.path.write_text(json.dumps(state), encoding='utf-8')
        before = self.snapshot()
        with self.assertRaises(PipelineRegistrationError): self.register()
        self.assertFalse(self.manifests())
        self.assert_preserved(before)

    def test_missing_run_does_not_create_directories(self):
        missing = pipeline_state.RUNS_ROOT / 'missing'
        with self.assertRaises(PipelineRegistrationError): self.register('missing')
        self.assertFalse(missing.exists())

    def test_flow_receipt_mismatch_rejected(self):
        path = self.store.receipt_path('flow')
        data = json.loads(path.read_bytes())
        data['outputs'][0]['sha256'] = '0' * 64
        path.write_text(json.dumps(data), encoding='utf-8')
        before = self.snapshot()
        with self.assertRaises(PipelineRegistrationError): self.register()
        self.assertFalse(self.manifests())
        self.assert_preserved(before)

    def test_result_hash_mismatch_rejected_before_runner(self):
        path = PROJECT_ROOT / self.flow['jobs'][0]['path']
        path.write_bytes(path.read_bytes() + b' ')
        before = self.snapshot()
        with patch('app.pipeline.fake_orchestrator.run_fake_job_once', side_effect=AssertionError('NO_REGISTRATION')):
            with self.assertRaises(PipelineRegistrationError): self.register()
        self.assert_preserved(before)

    def test_flow_results_hash_mismatch_rejected(self):
        self.flow_path.write_bytes(self.flow_path.read_bytes() + b' ')
        with self.assertRaises(PipelineRegistrationError): self.register()
        self.assertFalse(self.manifests())

    def test_job_identity_mismatch_rejected_before_any_registration(self):
        path = self.store.flow_store.path
        original = path.read_bytes()
        for field in ('asset_id', 'operation_key'):
            data = json.loads(original)
            data['jobs'][self.selected[0]][field] = 'wrong_identity'
            path.write_text(json.dumps(data), encoding='utf-8')
            with self.assertRaises(PipelineRegistrationError): self.register()
            self.assertFalse(self.manifests())

    def test_backend_input_and_output_mismatch_rejected(self):
        path = self.store.flow_root / 'backend/fake_backend.json'
        original = path.read_bytes()
        job = self.store.flow_store.read_snapshot()[self.selected[0]]
        for field, value in (('input_key', 'f' * 64), ('outputs', 2), ('outcome', 'unknown'), ('asset_id', 'wrong')):
            data = json.loads(original)
            data['operations'][job.operation_key][field] = value
            path.write_text(json.dumps(data), encoding='utf-8')
            with self.assertRaises(PipelineRegistrationError): self.register()
            self.assertFalse(self.manifests())

    def test_requests_hash_or_prompt_mismatch_rejected(self):
        path = self.store.child('scene_requests.json')
        data = json.loads(path.read_bytes())
        data['scenes'][0]['prompt'] = 'changed synthetic prompt'
        path.write_text(json.dumps(data), encoding='utf-8')
        with self.assertRaises(PipelineRegistrationError): self.register()

    def test_partial_failure_preserves_success_and_retry_reuses_it(self):
        import app.pipeline.fake_orchestrator as module
        original = module.run_fake_job_once
        count = []
        def fail_second(**kwargs):
            count.append(kwargs['job_id'])
            if len(count) == 2: raise RegistrationError('synthetic failure')
            return original(**kwargs)
        with patch.object(module, 'run_fake_job_once', side_effect=fail_second): result = self.register()
        self.assertFalse(result.registered)
        self.assertEqual(result.pipeline_status, 'completed')
        self.assertEqual(result.registration_status, 'failed')
        self.assertEqual(len(result.registrations), 1)
        self.assertEqual(result.failed_job_id, self.selected[1])
        self.assertEqual(len(self.manifests()), 1)
        first = self.manifests()[0]
        raw, mtime = first.read_bytes(), first.stat().st_mtime_ns
        retry = self.register()
        self.assertTrue(retry.registered)
        self.assertEqual(result.registrations[0], retry.registrations[0])
        self.assertEqual((first.read_bytes(), first.stat().st_mtime_ns), (raw, mtime))
        self.assert_preserved()

    def test_busy_is_distinct_from_manifest_conflict(self):
        artifacts = self.artifacts()
        with artifacts._locked(ROOT_ID): result = self.register()
        self.assertEqual(result.registration_status, 'busy')
        self.assertFalse(result.registered)
        success = self.register()
        path = artifacts.manifest_path(ROOT_ID, success.registrations[0].artifact.relative_path)
        data = json.loads(path.read_bytes())
        data['producer'] = 'other_fixture'
        path.write_text(json.dumps(data), encoding='utf-8')
        before = path.read_bytes()
        conflict = self.register()
        self.assertEqual(conflict.registration_status, 'conflict')
        self.assertEqual(path.read_bytes(), before)
        self.assert_preserved()

    def test_audio_is_rejected_after_only_state_metadata_read(self):
        state = json.loads(self.store.path.read_bytes())
        # Deliberately incomplete: rejection must precede legacy audio validation.
        state['config']['audio'] = {'inputs': [{'path': 'assets/voice/DO_NOT_OPEN.wav'}]}
        self.store.path.write_text(json.dumps(state), encoding='utf-8')
        original = Path.open
        opened = []
        def observe(path, *args, **kwargs):
            opened.append(path)
            if path != self.store.path: raise AssertionError('NO_OTHER_FILE_ACCESS')
            return original(path, *args, **kwargs)
        with (patch.object(Path, 'open', new=observe),
              patch('app.pipeline.fake_orchestrator.file_hash', side_effect=AssertionError('NO_HASH')),
              patch('app.pipeline.fake_orchestrator.digest', side_effect=AssertionError('NO_HASH'))):
            with self.assertRaises(PipelineRegistrationError) as error: self.register()
        self.assertIn('AUDIO', str(error.exception))
        self.assertEqual(opened, [self.store.path])

    def test_existing_pipeline_resume_and_status_contract_preserved(self):
        self.register()
        before = self.snapshot()
        report = resume('selected')
        self.assertEqual(report['status'], 'completed')
        self.assert_preserved(before)

    def test_cli_returns_separate_pipeline_and_registration_results(self):
        with self.guards(), redirect_stdout(StringIO()) as output:
            code = main(['--run-id', 'selected'])
        self.assertEqual(code, 0)
        report = json.loads(output.getvalue())
        self.assertEqual(report['pipeline']['status'], 'completed')
        self.assertEqual(report['registration']['status'], 'completed')
        self.assertEqual(report['registration']['count'], 5)

    def test_concurrent_registration_preserves_one_manifest_per_job(self):
        import app.pipeline.fake_orchestrator as module
        original = module.run_fake_job_once
        barrier = threading.Barrier(2)
        local = threading.local()
        def synchronized(**kwargs):
            if not getattr(local, 'started', False):
                local.started = True
                barrier.wait(timeout=10)
            return original(**kwargs)
        with self.guards(), patch.object(module, 'run_fake_job_once', side_effect=synchronized):
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: register_completed_pipeline('selected'), range(2)))
        self.assertTrue(any(item.registered for item in results))
        self.assertTrue(all(item.registration_status in ('completed', 'busy') for item in results))
        retry = self.register()
        self.assertTrue(retry.registered)
        self.assertEqual(len(self.manifests()), 5)
        self.assert_preserved()

    def test_unknown_schema_and_stage_input_hash_are_rejected(self):
        original = self.store.path.read_bytes()
        for mutate in (lambda data: data.update(schema_version=2),
                       lambda data: data['steps']['flow'].update(input_hash='0' * 64)):
            data = json.loads(original)
            mutate(data)
            self.store.path.write_text(json.dumps(data), encoding='utf-8')
            with self.assertRaises(PipelineRegistrationError): self.register()
            self.assertFalse(self.manifests())

    def test_unsafe_run_id_rejected_without_new_files(self):
        before = self.snapshot()
        for value in ('../escape', '/absolute', 'C:/outside', ''):
            with self.subTest(value=value), self.assertRaises(PipelineRegistrationError): self.register(value)
        self.assert_preserved(before)

    def test_missing_backend_rejected_without_recreation(self):
        path = self.store.flow_root / 'backend/fake_backend.json'
        path.unlink()
        with self.assertRaises(PipelineRegistrationError): self.register()
        self.assertFalse(path.exists())
        self.assertFalse(self.manifests())

    def test_flow_receipt_cannot_redirect_hashing_to_user_media(self):
        receipt_path = self.store.receipt_path('flow')
        receipt = json.loads(receipt_path.read_bytes())
        receipt['outputs'][1]['path'] = 'assets/voice/DO_NOT_OPEN.wav'
        receipt_path.write_text(json.dumps(receipt), encoding='utf-8')
        with self.assertRaises(PipelineRegistrationError): self.register()
        self.assertFalse(self.manifests())

    def test_request_receipt_mismatch_rejected(self):
        receipt_path = self.store.receipt_path('requests')
        receipt = json.loads(receipt_path.read_bytes())
        receipt['input_hash'] = '0' * 64
        receipt_path.write_text(json.dumps(receipt), encoding='utf-8')
        with self.assertRaises(PipelineRegistrationError): self.register()

    def test_reviewed_completed_flow_job_reuses_artifact(self):
        first = self.register()
        self.store.flow_store.review(self.selected[0], user_confirmed=True, now=datetime.now(timezone.utc))
        before = self.snapshot()
        second = self.register()
        self.assertEqual(first.registrations, second.registrations)
        self.assert_preserved(before)

    def test_hardlinked_output_rejected_before_hashing_its_payload(self):
        import app.pipeline.fake_orchestrator as module
        path = PROJECT_ROOT / self.flow['jobs'][0]['path']
        alias = path.parent / 'temporary_alias.json'
        os.link(path, alias)
        original = module.file_hash
        def guarded_hash(candidate):
            if candidate == path: raise AssertionError('DO_NOT_HASH_LINKED_PAYLOAD')
            return original(candidate)
        with patch.object(module, 'file_hash', side_effect=guarded_hash):
            with self.assertRaises(PipelineRegistrationError): self.register()
        self.assertFalse(self.manifests())
