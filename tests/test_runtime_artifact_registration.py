"""Runtime-to-artifact wiring with unit drivers and real temporary file stores."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock, patch
import unittest

import test_playwright_runtime as fixtures
from app.flow.artifact_store import ArtifactStore
from app.flow.artifacts import Artifact
from app.flow.state_store import file_lock
from app.flow import runtime_artifact_registration as registration


class RuntimeArtifactTests(unittest.TestCase):
    def setUp(self):
        self.c = fixtures.PortRuntimeTests()
        self.c.setUp()
        self.addCleanup(self.c.doCleanups)
        self.assertTrue(self.c.port.start().ok)
        self.store = ArtifactStore(project_root=self.c.c.root, roots={},
            sandbox_roots={'runtime': self.c.cfg.temporary_path})
        self.args = dict(run_store=self.c.c.runs, job_id='job_1',
            artifact_store=self.store, root_id='runtime')

    def register(self, **kwargs):
        return registration.capture_and_register_runtime_fixture(**{**self.args, **kwargs})

    def test_automatic_capture_publish_link_and_idempotent_retry(self):
        original = self.c.c.runs.path.read_bytes()
        result = self.register(port=self.c.port)
        self.assertTrue(result.ok, result.code)
        self.assertTrue(result.artifact_registered)
        self.assertTrue(result.run_linked)
        self.assertEqual(result.artifact.kind, 'synthetic_fixture')
        self.assertEqual(result.artifact.media_type, 'image/png')
        self.assertEqual(result.artifact.metadata['capture_backend'], 'playwright_chromium')
        self.assertEqual(result.artifact.metadata['source'], 'fixed_local_html')
        manifest = self.store.manifest_path('runtime', result.artifact.relative_path)
        before = manifest.read_bytes()
        with patch.object(self.c.port, 'check_local_fixture', side_effect=AssertionError('recapture')):
            repeated = self.register(port=self.c.port)
            registration_only = self.register()
        self.assertTrue(repeated.ok)
        self.assertEqual(result.artifact, repeated.artifact)
        self.assertEqual(result.artifact, registration_only.artifact)
        self.assertEqual(before, manifest.read_bytes())
        self.assertEqual(original, self.c.c.runs.path.read_bytes())
        self.assertEqual(len(list(self.c.cfg.temporary_path.glob('*.png'))), 1)
        self.assertEqual(len(list(manifest.parent.glob('*.json'))), 1)

    def test_publish_failure_preserves_capture_and_retries_registration_only(self):
        with patch.object(self.store, 'publish', side_effect=OSError('private path')):
            failed = self.register(port=self.c.port)
        self.assertFalse(failed.ok)
        self.assertFalse(failed.run_linked)
        self.assertTrue(failed.retryable)
        self.assertEqual(failed.status, 'registration_pending')
        files = list(self.c.cfg.temporary_path.glob('*.png'))
        self.assertEqual(len(files), 1)
        before = files[0].read_bytes()
        with patch.object(self.c.port, 'check_local_fixture', side_effect=AssertionError('recapture')):
            resumed = self.register()
        self.assertTrue(resumed.ok)
        self.assertEqual(before, files[0].read_bytes())

    def test_real_store_publication_io_error_is_registration_only_retryable(self):
        with patch.object(self.store, '_publish_bytes', side_effect=OSError('disk')):
            failed = self.register(port=self.c.port)
        self.assertFalse(failed.ok)
        self.assertEqual(failed.code, 'RUNTIME_ARTIFACT_IO_FAILED')
        self.assertTrue(failed.retryable)
        self.assertEqual(failed.status, 'registration_pending')
        self.assertTrue(self.register().ok)

    def test_hash_mismatch_refuses_registration_and_recapture(self):
        original = self.c.runtime.check_local_fixture
        def bad_evidence():
            return replace(original(), sha256='0'*64)
        with patch.object(self.c.runtime, 'check_local_fixture', side_effect=bad_evidence):
            result = self.register(port=self.c.port)
        self.assertFalse(result.ok)
        self.assertFalse(result.run_linked)
        self.assertFalse(self.register(port=self.c.port).ok)
        self.assertEqual(len(list(self.c.cfg.temporary_path.glob('*.png'))), 1)

    def test_unapproved_root_is_rejected_before_capture(self):
        with patch.object(self.c.port, 'check_local_fixture') as capture:
            result = self.register(port=self.c.port, root_id='unknown')
        self.assertFalse(result.ok)
        capture.assert_not_called()

    def test_wrong_port_job_is_rejected_before_capture(self):
        with patch.object(self.c.port, 'matches_run_record', return_value=False), \
             patch.object(self.c.port, 'check_local_fixture') as capture:
            result = self.register(port=self.c.port)
        self.assertFalse(result.ok)
        capture.assert_not_called()

    def new_local_port(self):
        from app.flow.playwright_runtime import LocalPlaywrightRuntime
        config = replace(self.c.cfg, profile_name='runtime_fresh_profile')
        driver = Mock()
        driver.chromium.launch_persistent_context.return_value = fixtures.Context()
        runtime = LocalPlaywrightRuntime(config, _driver_factory=lambda:driver)
        port = self.c.c.make_port(runtime_factory=lambda:runtime)
        self.addCleanup(port.close)
        return port

    def assert_no_capture_receipt(self):
        directory = self.c.c.runs.directory/'runtime_artifacts'
        self.assertEqual(list(directory.glob('*.json')), [])

    def test_unstarted_port_does_not_poison_later_valid_capture(self):
        self.c.port.close()
        port = self.new_local_port()
        self.assertFalse(self.register(port=port).ok)
        self.assert_no_capture_receipt()
        self.assertTrue(port.start().ok)
        self.assertTrue(self.register(port=port).ok)

    def test_closed_port_does_not_poison_later_valid_capture(self):
        self.c.port.close()
        self.assertFalse(self.register(port=self.c.port).ok)
        self.assert_no_capture_receipt()
        port = self.new_local_port()
        self.assertTrue(port.start().ok)
        self.assertTrue(self.register(port=port).ok)

    def test_simulated_port_cannot_create_capture_intent(self):
        self.c.port.close()
        simulated = self.c.c.make_port()
        self.addCleanup(simulated.close)
        self.assertTrue(simulated.start().ok)
        self.assertFalse(self.register(port=simulated).ok)
        self.assert_no_capture_receipt()

    def test_link_failure_after_manifest_commit_can_reconcile_without_capture(self):
        original = registration._write_receipt
        def write(path, receipt):
            if receipt['state'] == 'registered':
                raise OSError('disk error with secret path')
            return original(path, receipt)
        with patch.object(registration, '_write_receipt', side_effect=write):
            failed = self.register(port=self.c.port)
        self.assertEqual(failed.code, 'RUNTIME_ARTIFACT_LINK_PENDING')
        self.assertTrue(failed.artifact_registered)
        self.assertFalse(failed.run_linked)
        self.assertNotIn('secret', repr(failed))
        manifest = self.store.manifest_path('runtime', failed.artifact.relative_path)
        before = manifest.read_bytes()
        resumed = self.register()
        self.assertTrue(resumed.ok)
        self.assertEqual(failed.artifact.artifact_id, resumed.artifact.artifact_id)
        self.assertEqual(before, manifest.read_bytes())

    def test_capture_interruption_is_unknown_and_never_recaptured(self):
        with patch.object(self.c.port, 'check_local_fixture', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.register(port=self.c.port)
        with patch.object(self.c.port, 'check_local_fixture', side_effect=AssertionError('recapture')):
            result = self.register(port=self.c.port)
        self.assertEqual(result.code, 'RUNTIME_ARTIFACT_CAPTURE_UNKNOWN')
        self.assertFalse(result.retryable)

    def test_publish_interruption_can_finish_existing_manifest(self):
        publish = self.store.publish
        def interrupted(*args):
            publish(*args)
            raise KeyboardInterrupt
        with patch.object(self.store, 'publish', side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt):
                self.register(port=self.c.port)
        resumed = self.register()
        self.assertTrue(resumed.ok)
        self.assertEqual(len(list(self.c.cfg.temporary_path.glob('*.png'))), 1)

    def test_png_crc_and_decoding_are_checked_even_with_matching_sha(self):
        data = bytearray(fixtures.png())
        data[-1] ^= 1
        with self.assertRaises(registration._Rejected):
            registration._png_metadata(bytes(data))
        metadata = registration._png_metadata(fixtures.png())
        self.assertEqual((metadata['width'], metadata['height']), (360, 640))

    def test_record_transition_after_capture_is_not_marked_registered(self):
        original = self.store.publish
        def changed(*args):
            path = original(*args)
            self.c.c.runs.transition('job_1', 'failed', expected_record_revision=1)
            return path
        with patch.object(self.store, 'publish', side_effect=changed):
            result = self.register(port=self.c.port)
        self.assertFalse(result.ok)
        self.assertTrue(result.artifact_registered)
        self.assertFalse(result.run_linked)
        self.assertEqual(self.c.c.runs.get('job_1').state, 'failed')

    def pending(self):
        with patch.object(self.store, 'publish', side_effect=OSError('injected')):
            result = self.register(port=self.c.port)
        self.assertEqual(result.status, 'registration_pending')
        return result.artifact

    def test_path_outside_approved_root_is_rejected_before_file_read(self):
        original = self.c.runtime.check_local_fixture
        def wrong_path():
            return replace(original(), screenshot_path=str(self.c.c.root/'unapproved.png'))
        with patch.object(self.c.runtime, 'check_local_fixture', side_effect=wrong_path), \
             patch.object(registration, '_read_png') as read:
            result = self.register(port=self.c.port)
        self.assertFalse(result.ok)
        read.assert_not_called()

    def test_tampered_known_file_is_not_registered_or_recaptured(self):
        artifact = self.pending()
        path = self.store.resolve('runtime', artifact.relative_path)
        path.write_bytes(b'changed')
        with patch.object(self.c.port, 'check_local_fixture', side_effect=AssertionError('recapture')):
            result = self.register(port=self.c.port)
        self.assertFalse(result.ok)
        self.assertFalse(result.run_linked)
        self.assertEqual(path.read_bytes(), b'changed')

    def test_receipt_corruption_is_rejected(self):
        self.pending()
        path = next((self.c.c.runs.directory/'runtime_artifacts').glob('*.json'))
        receipt = json.loads(path.read_text())
        receipt['state'] = 'registered'
        path.write_text(json.dumps(receipt))
        result = self.register()
        self.assertFalse(result.ok)
        self.assertFalse(result.run_linked)

    def test_coordinator_lock_contention_is_retryable_without_capture(self):
        key = hashlib.sha256(b'job_1').hexdigest()
        path = self.c.c.runs.directory/'locks'/('runtime_artifact_'+key+'.lock')
        with file_lock(path, root=self.c.c.runs.directory), \
             patch.object(self.c.port, 'check_local_fixture') as capture:
            result = self.register(port=self.c.port)
        self.assertEqual(result.code, 'RUNTIME_ARTIFACT_BUSY')
        self.assertTrue(result.retryable)
        capture.assert_not_called()

    def test_manifest_conflict_is_not_reported_as_busy(self):
        artifact = self.pending()
        path = self.store.resolve('runtime', artifact.relative_path)
        self.store.publish(replace(artifact, producer='other_producer'), path.read_bytes())
        result = self.register()
        self.assertEqual(result.code, 'RUNTIME_ARTIFACT_CONFLICT')
        self.assertFalse(result.retryable)
        self.assertFalse(result.run_linked)

    def test_temporary_source_hardlink_is_rejected_without_deletion(self):
        artifact = self.pending()
        path = self.store.resolve('runtime', artifact.relative_path)
        alias = path.with_suffix('.leftover')
        os.link(path, alias)
        self.assertFalse(self.register().ok)
        self.assertTrue(alias.exists())
        self.assertTrue(path.exists())

    def test_concurrent_registration_only_retries_reuse_one_manifest(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        artifact = self.pending()
        barrier = Barrier(2)
        def register():
            barrier.wait(timeout=10)
            return self.register()
        with ThreadPoolExecutor(2) as pool:
            results = [f.result(timeout=20) for f in (pool.submit(register), pool.submit(register))]
        self.assertTrue(any(r.ok for r in results))
        for result in results:
            if not result.ok:
                self.assertEqual(result.code, 'RUNTIME_ARTIFACT_BUSY')
                self.assertTrue(result.retryable)
        self.assertEqual(self.register().artifact, artifact)
        directory = self.store.manifest_path('runtime', artifact.relative_path).parent
        self.assertEqual(len(list(directory.glob('*.json'))), 1)

    def killed_registration(self, after_commit):
        artifact = self.pending()
        before = self.c.c.runs.path.read_bytes()
        code = '''
import os,sys
from pathlib import Path
from app.flow.artifact_store import ArtifactStore
from app.flow.online_run_store import OnlineRunStore
from app.flow.runtime_artifact_registration import capture_and_register_runtime_fixture
runs=OnlineRunStore(Path(sys.argv[1]))
store=ArtifactStore(project_root=runs.directory, roots={}, sandbox_roots={'runtime':Path(sys.argv[2])})
if sys.argv[3]=='after':
    original=store.publish
    def stopped(*args):
        original(*args)
        os._exit(73)
    store.publish=stopped
else:
    def stopped(*args):
        os._exit(73)
    store._publish_bytes=stopped
capture_and_register_runtime_fixture(run_store=runs,job_id='job_1',artifact_store=store,root_id='runtime')
os._exit(99)
'''
        child = subprocess.run([sys.executable, '-B', '-c', code, str(self.c.c.runs.directory),
            str(self.c.cfg.temporary_path), 'after' if after_commit else 'before'],
            cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=25,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        self.assertEqual(child.returncode, 73, child.stderr.decode(errors='replace'))
        resumed = self.register()
        self.assertTrue(resumed.ok, resumed.code)
        self.assertEqual(resumed.artifact, artifact)
        self.assertEqual(before, self.c.c.runs.path.read_bytes())
        self.assertEqual(len(list(self.c.cfg.temporary_path.glob('*.png'))), 1)

    def test_real_child_exit_before_manifest_publication_recovers(self):
        self.killed_registration(False)

    def test_real_child_exit_after_manifest_publication_recovers(self):
        self.killed_registration(True)

    def test_sandbox_check_opt_in_automatically_registers_and_returns_resume_context(self):
        from app.flow import playwright_runtime_check as check
        from app.flow.playwright_runtime import LocalPlaywrightRuntime
        self.assertTrue(self.c.port.close().ok)
        driver = Mock()
        driver.chromium.launch_persistent_context.return_value = fixtures.Context()
        def runtime(config):
            return LocalPlaywrightRuntime(config, _driver_factory=lambda: driver)
        with patch.dict(os.environ, {'USERNAME': 'WDAGUtilityAccount',
                'SUNNY_SESSION_ROOT': str(self.c.cfg.session_root),
                'SUNNY_CHROMIUM_EXECUTABLE': str(self.c.cfg.executable_path)}), \
             patch.object(check, '_sandbox_guard'), \
             patch.object(check, 'LocalPlaywrightRuntime', side_effect=runtime):
            result = check.run_check(approved=True, register_artifact=True)
        registered = result['registration']
        self.assertTrue(registered['artifact_registered'])
        self.assertTrue(registered['run_linked'])
        self.assertEqual(registered['kind'], 'synthetic_fixture')
        self.assertTrue(registered['artifact_id'].startswith('runtime_artifact_'))
        self.assertIn('ARTIFACT_OK', result['checks'])
        self.assertEqual(result['checks'][-1], 'CLEANUP_OK')
        from app.flow.online_run_store import OnlineRunStore
        runs = OnlineRunStore(Path(registered['run_directory']))
        self.assertEqual(runs.get(registered['job_id']).state, 'prepared')


if __name__ == '__main__':
    unittest.main()
