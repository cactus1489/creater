"""Existing-job verification only, with unit capture used solely to seed data."""
from dataclasses import replace
import importlib.util
from pathlib import Path
from unittest.mock import patch
import unittest

import test_runtime_artifact_registration as fixtures
from app.flow.artifact_store import ArtifactStoreError
from app.flow.online_run_store import RunStoreError
from app.flow import runtime_artifact_registration as registration


spec = importlib.util.spec_from_file_location('runtime_idempotency_check',
    Path(__file__).resolve().parents[1]/'config'/'check_runtime_artifact_idempotency.py')
checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checks)


class ExistingJobIdempotencyTests(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.RuntimeArtifactTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.registered = self.case.register(port=self.case.c.port)
        self.assertTrue(self.registered.ok)
        self.args = dict(run_directory=self.case.args['run_store'].directory,
            job_id='job_1', artifact_root=self.case.store.roots['runtime'], root_id='runtime')

    def test_existing_job_repeat_preserves_bytes_mtime_id_and_all_records(self):
        report = checks.verify_existing(**self.args)
        self.assertTrue(report['ok'])
        self.assertEqual(report['before'], report['after'])
        self.assertEqual(report['before']['artifact_id'], self.registered.artifact.artifact_id)
        self.assertEqual(report['before']['matching_artifact_count'], 1)
        self.assertEqual(report['before']['artifact_count'], 1)
        self.assertEqual(report['after']['record_state'], 'prepared')
        self.assertEqual(report['after']['receipt_state'], 'registered')
        self.assertTrue(all(report['unchanged'].values()))
        self.assertEqual(len(report['retries']), 2)

    def test_root_with_other_artifact_keeps_total_count_and_one_matching_id(self):
        artifact = self.registered.artifact
        other = replace(artifact, artifact_id='other_artifact', asset_id='other_asset',
                        operation_key='other_operation', relative_path='other.png')
        source = self.case.store.resolve('runtime', artifact.relative_path)
        self.case.store.publish(other, source.read_bytes())
        report = checks.verify_existing(**self.args)
        self.assertEqual(report['before']['artifact_count'], 2)
        self.assertEqual(report['after']['artifact_count'], 2)
        self.assertEqual(report['after']['matching_artifact_count'], 1)

    def test_registered_receipt_is_not_rewritten_even_if_writer_would_fail(self):
        with patch.object(registration, '_write_receipt', side_effect=OSError('should not write')) as write:
            report = checks.verify_existing(**self.args)
        self.assertTrue(report['ok'])
        write.assert_not_called()

    def test_isolated_receipt_failure_and_recovery_keep_original_job_untouched(self):
        report = checks.verify_existing(**self.args, check_recovery=True)
        recovery = report['recovery']
        self.assertTrue(report['ok'])
        self.assertTrue(recovery['isolated_copy'])
        self.assertEqual(recovery['job_id'], 'job_1')
        self.assertEqual(recovery['failure']['code'], 'RUNTIME_ARTIFACT_LINK_PENDING')
        self.assertTrue(recovery['failure']['artifact_registered'])
        self.assertFalse(recovery['failure']['run_linked'])
        self.assertEqual(recovery['failure']['receipt_state'], 'registration_pending')
        self.assertEqual(recovery['after']['receipt_state'], 'registered')
        self.assertEqual(recovery['after']['record_state'], 'prepared')
        self.assertEqual(recovery['after']['artifact_id'], report['before']['artifact_id'])
        self.assertEqual(report['before'], report['after'])
        self.assertTrue(all(report['unchanged'].values()))
        self.assertNotEqual(recovery['run_directory'], str(self.args['run_directory']))

    def test_missing_job_does_not_create_a_recovery_fixture(self):
        original = self.args['run_directory'].parent
        before = set(original.iterdir())
        with self.assertRaises(RunStoreError):
            checks.verify_existing(**{**self.args, 'job_id':'missing'}, check_recovery=True)
        self.assertEqual(before, set(original.iterdir()))

    def test_tampered_png_never_reports_success(self):
        artifact = self.registered.artifact
        source = self.case.store.resolve('runtime', artifact.relative_path)
        source.write_bytes(b'tampered')
        with self.assertRaises(ArtifactStoreError):
            checks.verify_existing(**self.args, check_recovery=True)
        self.assertEqual(source.read_bytes(), b'tampered')

    def test_reported_original_id_mismatch_stops_before_recovery_copy(self):
        parent = self.args['run_directory'].parent
        before = set(parent.iterdir())
        with self.assertRaisesRegex(checks.CheckError, 'EXPECTED_ARTIFACT_ID_MISMATCH'):
            checks.verify_existing(**self.args, check_recovery=True,
                                   expected_artifact_id='runtime_artifact_wrong')
        self.assertEqual(before, set(parent.iterdir()))

    def test_preexisting_duplicate_id_is_detected_without_repair(self):
        artifact = self.registered.artifact
        manifest = self.case.store.manifest_path('runtime', artifact.relative_path)
        duplicate = manifest.parent/'duplicate.json'
        duplicate.write_bytes(manifest.read_bytes())
        with self.assertRaisesRegex(checks.CheckError, 'DUPLICATE_ARTIFACT_ID'):
            checks.verify_existing(**self.args)
        self.assertTrue(duplicate.exists())

    def test_main_requires_sandbox_and_explicit_opt_in(self):
        args = ['--run-directory', str(self.args['run_directory']), '--job-id', 'job_1',
            '--artifact-root', str(self.args['artifact_root']), '--root-id', 'runtime']
        with patch.dict('os.environ', {'USERNAME':'ordinary_host_user'}), \
             patch.object(checks, 'verify_existing') as verify:
            self.assertEqual(checks.main(args), 1)
            self.assertEqual(checks.main(['--verify-existing-job', *args]), 1)
        verify.assert_not_called()


if __name__ == '__main__':
    unittest.main()
