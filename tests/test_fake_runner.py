"""One bounded fake tick and post-registration; no real browser or service."""

from contextlib import ExitStack, redirect_stdout, contextmanager
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone, timedelta
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from app.flow.fake_runner import run_fake_job_once, main
from app.flow.artifact_registration import RegistrationBusy, RegistrationConflict, RegistrationError, RegistrationEvidenceError
from app.flow.artifact_store import ArtifactStore
from app.flow.fake_adapter import FakeFlowAdapter
from app.flow.models import TaskSpec, GenerationSettings, JobState
from app.flow.policy import RunApproval, DailyLimits, PriceRule, PolicyBlocked
from app.flow.state_store import StateStore
from app.planner.reel_plan import PROJECT_ROOT, JOBS_ROOT


NOW = datetime(2026, 12, 9, tzinfo=timezone.utc)


class FakeRunnerTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        for name in ('socket.socket', 'socket.create_connection', 'socket.getaddrinfo',
                     'urllib.request.urlopen', 'app.flow.browser_session._start_runtime'):
            self.stack.enter_context(patch(name, side_effect=AssertionError('NO_NETWORK_OR_BROWSER')))
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(dir=JOBS_ROOT))).resolve()
        self.downloads = self.root / 'state' / 'downloads'
        self.downloads.mkdir(parents=True)
        self.artifacts = ArtifactStore(project_root=PROJECT_ROOT, roots={'fake': self.downloads})
        self.state = StateStore(self.root / 'state')
        self.adapter = FakeFlowAdapter(self.root / 'backend')
        self.task = TaskSpec('runner_fixture', '2026-12-09', 1, 'a' * 64, ('b' * 64,),
                             GenerationSettings('fake-image-v1', 'image'))
        self.state.register(self.task, now=NOW)
        self.approval = RunApproval(self.task.input_key, True, True, True, 'google_flow',
                                   ('reference_upload', 'image_generation'), 'synthetic_only')
        self.args = dict(state_store=self.state, adapter=self.adapter, job_id=self.task.job_id,
            approval=self.approval, artifact_store=self.artifacts, root_id='fake', project_root=PROJECT_ROOT,
            rules=[PriceRule('fake-image-v1', 'image', '2', source='synthetic_fixture')],
            limits=DailyLimits(1, '2'), clock=lambda: NOW)

    def run_job(self, **changes):
        return run_fake_job_once(**(self.args | changes))

    def snapshot(self):
        return {str(path.relative_to(self.root)): path.read_bytes() for path in self.root.rglob('*') if path.is_file()}

    def forbid_work(self):
        stack = ExitStack()
        for name in ('generate_image', 'generate_video', 'get_generation_status', 'download'):
            stack.enter_context(patch.object(self.adapter, name, side_effect=AssertionError('NO_REEXECUTION')))
        stack.enter_context(patch.object(self.adapter.backend, 'update', side_effect=AssertionError('NO_BACKEND_UPDATE')))
        stack.enter_context(patch('app.flow.fake_runner.FlowEngine.tick', side_effect=AssertionError('NO_SECOND_TICK')))
        return stack

    def test_normal_execution_registers_actual_download(self):
        result = self.run_job()
        self.assertTrue(result.registered)
        self.assertEqual(result.status, 'registered')
        self.assertEqual(result.job.state, JobState.DOWNLOADED)
        self.assertEqual(result.registration.artifact.asset_id, result.job.asset_id)
        self.assertEqual(result.registration.artifact.operation_key, result.job.operation_key)
        self.assertEqual(result.registration.artifact.kind, 'fake_metadata')
        self.assertEqual(result.registration.path, PROJECT_ROOT / result.job.result_file_path)
        self.assertEqual(self.adapter.stats()['generated'], 1)
        self.assertEqual(self.artifacts.load('fake', result.registration.artifact.relative_path), result.registration.artifact)

    def test_second_execution_only_registers_and_preserves_all_files(self):
        first = self.run_job()
        before = self.snapshot()
        mtime = first.registration.path.stat().st_mtime_ns
        with self.forbid_work(): second = self.run_job()
        self.assertEqual(first.registration.artifact, second.registration.artifact)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(first.registration.path.stat().st_mtime_ns, mtime)

    def test_reviewed_job_only_registers(self):
        self.run_job()
        self.state.review(self.task.job_id, user_confirmed=True, now=NOW)
        before = self.snapshot()
        with self.forbid_work(): result = self.run_job()
        self.assertEqual(result.job.state, JobState.REVIEWED)
        self.assertEqual(self.snapshot(), before)

    def test_delayed_job_not_registered_or_automatically_polled(self):
        self.adapter.scenario = 'delayed'
        result = self.run_job()
        self.assertFalse(result.registered)
        self.assertEqual(result.status, 'not_ready')
        self.assertEqual(result.job.state, JobState.GENERATING)
        before = self.snapshot()
        with self.forbid_work(): repeat = self.run_job()
        self.assertFalse(repeat.registered)
        self.assertEqual(self.snapshot(), before)

    def test_download_failure_does_not_trigger_runner_retry(self):
        self.adapter.scenario = 'download_failed'
        first = self.run_job()
        self.assertEqual(first.job.state, JobState.COMPLETED)
        self.assertIsNone(first.registration)
        before = self.snapshot()
        with self.forbid_work(): self.assertFalse(self.run_job().registered)
        self.assertEqual(self.snapshot(), before)

    def test_missing_approval_uses_existing_engine_policy(self):
        result = self.run_job(approval=replace(self.approval, generation_approved=False))
        self.assertEqual(result.job.state, JobState.BLOCKED)
        self.assertIsNone(result.registration)
        self.assertFalse(self.adapter.backend.path.exists())

    def test_exact_fake_type_is_checked_even_after_completion(self):
        self.run_job()
        class WrappedFake(FakeFlowAdapter): pass
        wrong = WrappedFake(self.adapter.directory)
        before = self.snapshot()
        with self.assertRaises(PolicyBlocked): self.run_job(adapter=wrong)
        self.assertEqual(self.snapshot(), before)

    def test_registration_failure_preserves_completed_job_and_result(self):
        import app.flow.fake_runner as module
        original = module.register_completed_fake_job
        captured = {}
        def fail(**kwargs):
            captured['job'] = deepcopy(kwargs['job'].to_dict())
            captured['state'] = self.state.path.read_bytes()
            captured['backend'] = self.adapter.backend.path.read_bytes()
            captured['path'] = PROJECT_ROOT / kwargs['job'].result_file_path
            captured['raw'] = captured['path'].read_bytes()
            raise RegistrationError('synthetic registration failure')
        with patch.object(module, 'register_completed_fake_job', side_effect=fail):
            with self.assertRaises(RegistrationError): self.run_job()
        self.assertEqual(self.state.get(self.task.job_id).to_dict(), captured['job'])
        self.assertEqual(self.state.path.read_bytes(), captured['state'])
        self.assertEqual(self.adapter.backend.path.read_bytes(), captured['backend'])
        self.assertEqual(captured['path'].read_bytes(), captured['raw'])
        with self.forbid_work(): self.assertTrue(self.run_job().registered)

    def test_busy_can_retry_registration_only(self):
        self.run_job()
        before = self.snapshot()
        with self.artifacts._locked('fake'):
            with self.assertRaises(RegistrationBusy): self.run_job()
        with self.forbid_work(): self.assertTrue(self.run_job().registered)
        self.assertEqual(self.snapshot(), before)

    def test_immutable_manifest_conflict_is_not_overwritten_or_retried(self):
        result = self.run_job()
        manifest = self.artifacts.manifest_path('fake', result.registration.artifact.relative_path)
        data = json.loads(manifest.read_bytes())
        data['producer'] = 'different_fixture'
        manifest.write_text(json.dumps(data), encoding='utf-8')
        before = self.snapshot()
        with self.forbid_work(), self.assertRaises(RegistrationConflict): self.run_job()
        self.assertEqual(self.snapshot(), before)

    def test_wrong_asset_and_operation_rejected_without_state_changes(self):
        self.run_job()
        for field in ('asset_id', 'operation_key'):
            initial = self.state.path.read_bytes()
            self.state.update(lambda jobs: setattr(jobs[self.task.job_id], field, 'wrong_identity'))
            before = self.snapshot()
            with self.forbid_work(), self.assertRaises(RegistrationEvidenceError): self.run_job()
            self.assertEqual(self.snapshot(), before)
            self.state.path.write_bytes(initial)

    def test_unapproved_root_rejected_before_engine_execution(self):
        before = self.snapshot()
        with patch('app.flow.fake_runner.FlowEngine.tick', side_effect=AssertionError('NO_TICK')):
            with self.assertRaises(ValueError): self.run_job(root_id='unknown')
        self.assertEqual(self.snapshot(), before)

    def test_cli_fresh_demo_and_repeat_only_reuses_own_results(self):
        directory = self.root / 'cli_demo'
        argv = ['--demo', '--directory', str(directory)]
        output = StringIO()
        with redirect_stdout(output): code = main(argv)
        self.assertEqual(code, 0)
        first = json.loads(output.getvalue())
        self.assertTrue(first['registered'])
        self.assertEqual(first['state'], 'downloaded')
        before = {str(p): p.read_bytes() for p in directory.rglob('*') if p.is_file()}
        with patch('app.flow.fake_runner.FlowEngine.tick', side_effect=AssertionError('NO_REPEAT_TICK')):
            with redirect_stdout(StringIO()) as repeated: self.assertEqual(main(argv), 0)
        self.assertEqual(json.loads(repeated.getvalue())['artifact_id'], first['artifact_id'])
        self.assertEqual({str(p): p.read_bytes() for p in directory.rglob('*') if p.is_file()}, before)

    def test_cli_refuses_existing_unowned_directory_without_writes(self):
        unknown = self.root / 'existing'
        unknown.mkdir()
        marker = unknown / 'keep.txt'
        marker.write_text('synthetic existing data', encoding='utf-8')
        with redirect_stdout(StringIO()) as output:
            code = main(['--demo', '--directory', str(unknown)])
        self.assertEqual(code, 1)
        self.assertEqual(list(unknown.iterdir()), [marker])
        self.assertEqual(marker.read_text(encoding='utf-8'), 'synthetic existing data')

    def test_cli_registration_error_reports_phase_and_preserves_download(self):
        directory = self.root / 'failed_cli'
        with patch('app.flow.fake_runner.register_completed_fake_job', side_effect=RegistrationConflict('synthetic')):
            with redirect_stdout(StringIO()) as output:
                code = main(['--demo', '--directory', str(directory)])
        result = json.loads(output.getvalue())
        self.assertEqual(code, 4)
        self.assertEqual(result['phase'], 'registration')
        self.assertEqual(result['state'], 'downloaded')
        self.assertFalse(result['registered'])
        before = {str(p): p.read_bytes() for p in directory.rglob('*') if p.is_file()}
        with redirect_stdout(StringIO()) as retry:
            with patch('app.flow.fake_runner.FlowEngine.tick', side_effect=AssertionError('NO_REEXECUTION')):
                self.assertEqual(main(['--demo', '--directory', str(directory)]), 0)
        self.assertTrue(json.loads(retry.getvalue())['registered'])
        for path, raw in before.items(): self.assertEqual(Path(path).read_bytes(), raw)

    def test_module_command_runs_offline(self):
        directory = self.root / 'command'
        code = "import runpy,sys; from unittest.mock import patch; from contextlib import ExitStack\nwith ExitStack() as stack:\n for name in ('socket.socket','socket.create_connection','socket.getaddrinfo','urllib.request.urlopen','app.flow.browser_session._start_runtime'):\n  stack.enter_context(patch(name, side_effect=AssertionError('NO_NETWORK_OR_BROWSER')))\n sys.argv=['app.flow.fake_runner','--demo','--directory',sys.argv[1]]\n runpy.run_module('app.flow.fake_runner',run_name='__main__')"
        result = subprocess.run([sys.executable, '-B', '-c', code, str(directory)],
            cwd=PROJECT_ROOT, capture_output=True, text=True, timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertTrue(report['registered'])
        self.assertEqual(report['real_generations'], 0)
        self.assertFalse(report['network_used'])

    def test_unknown_submission_is_never_reexecuted(self):
        self.adapter.scenario = 'unknown'
        first = self.run_job()
        self.assertEqual(first.job.state, JobState.SUBMITTED_UNKNOWN)
        before = self.snapshot()
        with self.forbid_work(): self.assertFalse(self.run_job().registered)
        self.assertEqual(self.snapshot(), before)

    def test_different_result_bytes_are_not_adopted_or_overwritten(self):
        result = self.run_job()
        result.registration.path.write_bytes(b'different synthetic result')
        before = self.snapshot()
        with self.forbid_work(), self.assertRaises(RegistrationEvidenceError): self.run_job()
        self.assertEqual(self.snapshot(), before)

    def test_cli_registration_failure_codes_remain_separate(self):
        directory = self.root / 'error_codes'
        args = ['--demo', '--directory', str(directory)]
        with redirect_stdout(StringIO()): self.assertEqual(main(args), 0)
        before = {str(p): p.read_bytes() for p in directory.rglob('*') if p.is_file()}
        for error, code, status in ((RegistrationBusy('synthetic'), 3, 'registration_busy'),
                                    (RegistrationConflict('synthetic'), 4, 'registration_conflict'),
                                    (RegistrationError('synthetic'), 5, 'registration_failed')):
            with patch('app.flow.fake_runner.register_completed_fake_job', side_effect=error) as register:
                with redirect_stdout(StringIO()) as output:
                    self.assertEqual(main(args), code)
                register.assert_called_once()
                report = json.loads(output.getvalue())
                self.assertEqual(report['status'], status)
                self.assertEqual(report['state'], 'downloaded')
        self.assertEqual({str(p): p.read_bytes() for p in directory.rglob('*') if p.is_file()}, before)

    def test_cli_runner_lock_busy_is_not_a_registration_failure(self):
        from app.flow.state_store import file_lock
        directory = self.root / 'runner_busy'
        args = ['--demo', '--directory', str(directory)]
        with redirect_stdout(StringIO()): self.assertEqual(main(args), 0)
        with file_lock(directory / 'runner.lock'):
            with redirect_stdout(StringIO()) as output: code = main(args)
        report = json.loads(output.getvalue())
        self.assertEqual(code, 3)
        self.assertEqual(report['phase'], 'prepare')
        self.assertEqual(report['status'], 'runner_busy')

    def test_cli_delayed_run_does_not_poll_on_reexecution(self):
        import app.flow.fake_runner as module
        original = module.FakeFlowAdapter
        directory = self.root / 'delayed_cli'
        args = ['--demo', '--directory', str(directory)]
        with patch.object(module, 'FakeFlowAdapter', side_effect=lambda path: original(path, scenario='delayed')):
            with redirect_stdout(StringIO()) as output: self.assertEqual(main(args), 2)
        self.assertEqual(json.loads(output.getvalue())['state'], 'generating')
        before = {str(p): p.read_bytes() for p in directory.rglob('*') if p.is_file()}
        with patch.object(module.FlowEngine, 'tick', side_effect=AssertionError('NO_EXTRA_POLL')):
            with redirect_stdout(StringIO()): self.assertEqual(main(args), 2)
        self.assertEqual({str(p): p.read_bytes() for p in directory.rglob('*') if p.is_file()}, before)

    def test_cli_reexecution_next_day_uses_persisted_task(self):
        directory = self.root / 'next_day'
        args = ['--demo', '--directory', str(directory)]
        with redirect_stdout(StringIO()) as first: self.assertEqual(main(args), 0)
        with patch('app.flow.fake_runner.datetime') as clock:
            clock.now.return_value = NOW + timedelta(days=3)
            with patch('app.flow.fake_runner.FlowEngine.tick', side_effect=AssertionError('NO_NEW_DAY_GENERATION')):
                with redirect_stdout(StringIO()) as second: self.assertEqual(main(args), 0)
        self.assertEqual(json.loads(first.getvalue())['artifact_id'], json.loads(second.getvalue())['artifact_id'])

    def test_invalid_approval_type_rejected_before_engine_state_changes(self):
        before = self.snapshot()
        with self.assertRaises(ValueError): self.run_job(approval=None)
        self.assertEqual(self.snapshot(), before)

    def test_cli_cleanup_error_emits_one_failure_report(self):
        import app.flow.fake_runner as module
        original = module.file_lock
        @contextmanager
        def fail_after_release(*args, **kwargs):
            with original(*args, **kwargs): yield
            raise OSError('synthetic runner cleanup error')
        directory = self.root / 'cleanup_error'
        with patch.object(module, 'file_lock', fail_after_release):
            with redirect_stdout(StringIO()) as output:
                code = main(['--demo', '--directory', str(directory)])
        self.assertEqual(code, 1)
        report = json.loads(output.getvalue())
        self.assertFalse(report['registered'])
        self.assertEqual(report['status'], 'runner_failed')

    def test_concurrent_stale_snapshot_cannot_trigger_an_extra_tick(self):
        self.adapter.scenario = 'delayed'
        original = self.state.read_snapshot
        captured, release = threading.Event(), threading.Event()
        local = threading.local()
        def controlled_snapshot(*args, **kwargs):
            result = original(*args, **kwargs)
            if getattr(local, 'stale_reader', False) and not getattr(local, 'captured', False):
                local.captured = True
                captured.set()
                if not release.wait(10): raise AssertionError('snapshot interleave timeout')
            return result
        def stale_call():
            local.stale_reader = True
            return self.run_job()
        with patch.object(self.state, 'read_snapshot', side_effect=controlled_snapshot):
            with patch.object(self.adapter, 'get_generation_status', wraps=self.adapter.get_generation_status) as poll:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    stale = pool.submit(stale_call)
                    try:
                        self.assertTrue(captured.wait(5))
                        fresh = pool.submit(self.run_job).result(timeout=10)
                        self.assertFalse(fresh.registered)
                    finally:
                        release.set()
                    self.assertFalse(stale.result(timeout=10).registered)
                self.assertEqual(poll.call_count, 1)
        self.assertEqual(self.state.get(self.task.job_id).state, JobState.GENERATING)
