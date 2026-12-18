"""Filesystem-only storage tests with synthetic bytes and isolated roots."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import subprocess
import sys
import unittest
from unittest.mock import patch

from app.flow.artifacts import ArtifactError
from app.flow.artifact_store import ArtifactStore, ArtifactStoreError, ArtifactConflict
from test_artifacts import artifact


class ArtifactStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.project = self.base / 'project'
        self.root = self.project / 'jobs'
        self.root.mkdir(parents=True)
        self.raw = b'{"not_media":true}\n'
        self.item = artifact(self.raw)
        self.store = ArtifactStore(project_root=self.project, roots={'jobs': self.root})

    def test_publish_load_and_idempotent_reuse(self):
        path = self.store.publish(self.item, self.raw)
        self.assertEqual(path.read_bytes(), self.raw)
        self.assertEqual(self.store.load('jobs', self.item.relative_path), self.item)
        self.assertEqual(self.store.publish(self.item, self.raw), path)
        self.assertEqual(self.store.verify(self.item), path)

    def test_hash_and_size_are_checked_before_publish(self):
        for item in (replace(self.item, sha256='0' * 64), replace(self.item, size_bytes=999)):
            with self.assertRaises(ArtifactStoreError): self.store.publish(item, self.raw)
        self.assertFalse((self.root / 'downloads').exists())

    def test_no_overwrite_and_no_identity_relabel(self):
        path = self.store.publish(self.item, self.raw)
        for item, raw in ((artifact(b'changed'), b'changed'),
                          (replace(self.item, artifact_id='different'), self.raw)):
            with self.assertRaises(ArtifactConflict): self.store.publish(item, raw)
        self.assertEqual(path.read_bytes(), self.raw)

    def test_existing_file_can_only_be_reused_if_identical(self):
        path = self.root / self.item.relative_path
        path.parent.mkdir()
        path.write_bytes(b'conflicting')
        with self.assertRaises(ArtifactStoreError): self.store.publish(self.item, self.raw)
        self.assertEqual(path.read_bytes(), b'conflicting')
        path.write_bytes(self.raw)
        self.store.publish(self.item, self.raw)
        self.assertEqual(self.store.load('jobs', self.item.relative_path), self.item)

    def test_explicit_roots_and_sandbox_exception(self):
        outside = self.base / 'sandbox'
        outside.mkdir()
        with self.assertRaises(ArtifactError): ArtifactStore(project_root=self.project, roots={'jobs': outside})
        local = ArtifactStore(project_root=self.project, roots={}, sandbox_roots={'local': outside})
        item = replace(self.item, root_id='local')
        self.assertTrue(local.publish(item, self.raw).is_relative_to(outside))
        for root in (Path('relative'), Path('//server/share')):
            with self.assertRaises(ArtifactError): ArtifactStore(project_root=self.project, roots={}, sandbox_roots={'x': root})
        with self.assertRaises(ArtifactError): self.store.resolve('unknown', 'a.json')
        for path in ('../outside', 'C:/outside', '.artifacts/store.lock'):
            with self.assertRaises(ArtifactError): self.store.resolve('jobs', path)

    def test_symlink_escape_and_aliases_rejected(self):
        outside = self.base / 'outside'
        outside.mkdir()
        alias = self.root / 'downloads'
        try:
            alias.symlink_to(outside, target_is_directory=True)
        except OSError:
            # Windows unprivileged symlink creation may be disabled. Exercise
            # the same reparse rejection branch without requiring admin rights.
            import app.flow.artifact_store as module
            original = module._is_link
            with patch.object(module, '_is_link', side_effect=lambda p: p == alias or original(p)):
                with self.assertRaises(ArtifactError): self.store.resolve('jobs', self.item.relative_path)
            return
        with self.assertRaises(ArtifactError): self.store.publish(self.item, self.raw)
        self.assertEqual(list(outside.iterdir()), [])
        with self.assertRaises(ArtifactError): ArtifactStore(project_root=self.project, roots={'alias': alias})

    def test_tampered_file_and_manifest(self):
        path = self.store.publish(self.item, self.raw)
        path.write_bytes(b'tamper')
        with self.assertRaises(ArtifactStoreError): self.store.load('jobs', self.item.relative_path)
        path.write_bytes(self.raw)
        manifest = self.store.manifest_path('jobs', self.item.relative_path)
        data = json.loads(manifest.read_text(encoding='utf-8'))
        data['sha256'] = '0' * 64
        manifest.write_text(json.dumps(data), encoding='utf-8')
        with self.assertRaises(ArtifactStoreError): self.store.load('jobs', self.item.relative_path)

    def test_manifest_location_mismatch(self):
        self.store.publish(self.item, self.raw)
        manifest = self.store.manifest_path('jobs', self.item.relative_path)
        data = self.item.to_dict()
        data['relative_path'] = 'other.json'
        manifest.write_text(json.dumps(data), encoding='utf-8')
        with self.assertRaises(ArtifactStoreError): self.store.load('jobs', self.item.relative_path)

    def test_manifest_failure_rolls_back_only_own_file_and_allows_retry(self):
        import app.flow.artifact_store as module
        original = module.os.link
        def fail_manifest(source, destination):
            if Path(destination).suffix == '.json' and '.artifacts' in Path(destination).parts:
                raise OSError('synthetic publish failure')
            return original(source, destination)
        with patch.object(module.os, 'link', side_effect=fail_manifest):
            with self.assertRaises(ArtifactStoreError): self.store.publish(self.item, self.raw)
        self.assertFalse((self.root / self.item.relative_path).exists())
        self.assertEqual(list(self.root.rglob('*.tmp')), [])
        self.store.publish(self.item, self.raw)
        self.assertEqual(self.store.load('jobs', self.item.relative_path), self.item)

    def test_failure_preserves_preexisting_identical_file(self):
        path = self.root / self.item.relative_path
        path.parent.mkdir()
        path.write_bytes(self.raw)
        with patch('app.flow.artifact_store.os.link', side_effect=OSError('failure')):
            with self.assertRaises(ArtifactStoreError): self.store.publish(self.item, self.raw)
        self.assertEqual(path.read_bytes(), self.raw)
        self.store.publish(self.item, self.raw)

    def test_missing_file_or_manifest_fails_closed(self):
        with self.assertRaises(ArtifactStoreError): self.store.load('jobs', self.item.relative_path)
        path = self.store.publish(self.item, self.raw)
        path.unlink()
        with self.assertRaises(ArtifactStoreError): self.store.load('jobs', self.item.relative_path)

    def test_concurrent_conflicting_publish(self):
        barrier = threading.Barrier(2)
        items = [(self.item, self.raw), (artifact(b'different'), b'different')]
        def publish(pair):
            barrier.wait()
            try:
                self.store.publish(*pair)
                return 'published'
            except ArtifactConflict:
                return 'conflict'
        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(publish, items))
        self.assertEqual(sorted(results), ['conflict', 'published'])
        loaded = self.store.load('jobs', self.item.relative_path)
        self.assertIn(loaded.sha256, [item.sha256 for item, _ in items])

    def test_fixture_kind_is_preserved_without_decoding_claims(self):
        raw = b'\x89PNG\r\n\x1a\nsynthetic-test-bytes'
        fixture = artifact(raw, kind='synthetic_fixture', media_type='image/png', relative_path='fixture.png')
        self.store.publish(fixture, raw)
        loaded = self.store.load('jobs', 'fixture.png')
        self.assertEqual(loaded.kind, 'synthetic_fixture')
        self.assertNotIn('decoded', loaded.verification)

    def test_native_lock_excludes_another_process(self):
        script = '''
import sys
from pathlib import Path
from app.flow.artifact_store import ArtifactStore, ArtifactConflict
store = ArtifactStore(project_root=Path(sys.argv[1]), roots={'jobs': Path(sys.argv[2])})
try:
    with store._locked('jobs'): pass
except ArtifactConflict:
    print('BUSY')
else:
    raise SystemExit('LOCK_NOT_HELD')
'''
        with self.store._locked('jobs'):
            result = subprocess.run([sys.executable, '-B', '-c', script, str(self.project), str(self.root)],
                                    cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'BUSY')

    def test_staging_fsync_failure_cleans_up(self):
        with patch('app.flow.artifact_store.os.fsync', side_effect=OSError('synthetic disk error')):
            with self.assertRaises(ArtifactStoreError): self.store.publish(self.item, self.raw)
        self.assertFalse((self.root / self.item.relative_path).exists())
        self.assertEqual(list(self.root.rglob('*.tmp')), [])
        self.store.publish(self.item, self.raw)

    def test_manifest_published_but_temp_cleanup_fails_is_not_rolled_back(self):
        original = Path.unlink
        failed = []
        def unlink(path, *args, **kwargs):
            if not failed and '.artifacts' in path.parts and path.suffix == '.tmp':
                failed.append(path)
                raise OSError('synthetic cleanup failure after commit')
            return original(path, *args, **kwargs)
        with patch.object(Path, 'unlink', new=unlink):
            with self.assertRaises(ArtifactStoreError): self.store.publish(self.item, self.raw)
        # The commit must remain a complete, reusable pair, even if temp cleanup failed.
        self.assertEqual(self.store.load('jobs', self.item.relative_path), self.item)
        for path in failed: path.unlink(missing_ok=True)

    def test_hardlinked_existing_files_are_rejected(self):
        outside = self.base / 'outside.json'
        outside.write_bytes(self.raw)
        target = self.root / self.item.relative_path
        target.parent.mkdir()
        os.link(outside, target)
        with self.assertRaises(ArtifactStoreError): self.store.publish(self.item, self.raw)
        self.assertEqual(outside.read_bytes(), self.raw)

    def test_identity_cannot_be_reused_at_another_location(self):
        self.store.publish(self.item, self.raw)
        with self.assertRaises(ArtifactConflict):
            self.store.publish(replace(self.item, relative_path='other.json'), self.raw)

    @unittest.skipUnless(os.name == 'nt', 'Windows case aliases')
    def test_case_alias_cannot_relabel_existing_artifact(self):
        self.store.publish(self.item, self.raw)
        alias = replace(self.item, relative_path=self.item.relative_path.upper(), artifact_id='different')
        with self.assertRaises(ArtifactStoreError): self.store.publish(alias, self.raw)
