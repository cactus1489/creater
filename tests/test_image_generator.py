"""Mock image generation, persistence, resume and renderer-boundary tests."""

import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.editor.scene_media import resolve_scene_media
from app.image_generator.base import BaseImageProvider
from app.image_generator.mock_provider import MockImageProvider
from app.image_generator.pipeline import run_pipeline, _save_report
from app.image_generator.prompt_builder import build_prompts
from app.planner.reel_plan import JOBS_ROOT, create_plan, save_plan


class ReportSaveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=JOBS_ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / "generation_report.json"
        self.path.write_text('{"context_hash":"same","attempt":1}', encoding="utf-8")
        self.before = self.path.read_bytes()
        self.report = {"context_hash": "same", "attempt": 2}

    def denied(self, code=5):
        error = PermissionError("simulated Windows file lock")
        error.winerror = code
        return error

    def test_transient_windows_lock_retries_with_closed_temp_and_publishes(self):
        replace = os.replace
        opened = []
        factory = tempfile.NamedTemporaryFile
        def temporary(*args, **kwargs):
            stream = factory(*args, **kwargs)
            opened.append(stream)
            return stream
        calls = []
        def locked_once(source, destination):
            self.assertTrue(opened[-1].closed)
            calls.append(Path(source))
            if len(calls) == 1:
                self.assertEqual(self.path.read_bytes(), self.before)
                raise self.denied()
            return replace(source, destination)
        with patch("app.image_generator.pipeline.tempfile.NamedTemporaryFile", side_effect=temporary), \
             patch("app.image_generator.pipeline.os.replace", side_effect=locked_once), \
             patch("time.sleep"):
            _save_report(self.path, self.report)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), self.report)
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(set(calls)), 1)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_persistent_windows_lock_is_bounded_and_preserves_old_report(self):
        with patch("app.image_generator.pipeline.os.replace", side_effect=self.denied(32)) as replace, \
             patch("time.sleep") as sleep:
            with self.assertRaisesRegex(PermissionError, "REPORT_REPLACE_BLOCKED"):
                _save_report(self.path, self.report)
        self.assertEqual(replace.call_count, 4)
        self.assertEqual(sleep.call_count, 3)
        self.assertEqual(self.path.read_bytes(), self.before)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_other_permission_error_is_not_retried(self):
        with patch("app.image_generator.pipeline.os.replace", side_effect=PermissionError("permanent")) as replace:
            with self.assertRaisesRegex(PermissionError, "permanent"):
                _save_report(self.path, self.report)
        self.assertEqual(replace.call_count, 1)
        self.assertEqual(self.path.read_bytes(), self.before)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_context_changed_during_retry_is_never_overwritten(self):
        changed = b'{"context_hash":"another-job","attempt":99}'
        def concurrent_change(*args):
            self.path.write_bytes(changed)
        with patch("app.image_generator.pipeline.os.replace", side_effect=self.denied(33)) as replace, \
             patch("time.sleep", side_effect=concurrent_change):
            with self.assertRaises(ValueError):
                _save_report(self.path, self.report)
        self.assertEqual(replace.call_count, 1)
        self.assertEqual(self.path.read_bytes(), changed)
        self.assertEqual(list(self.root.glob("*.tmp")), [])


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=JOBS_ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "script.json"
        self.plan = create_plan("아침 챙겨 먹기")
        save_plan(self.plan, self.source)
        self.output = self.root / "image-job"

    def test_prompts_include_shared_style_and_scene_fields(self):
        bundle = build_prompts(self.plan)
        self.assertEqual(len(bundle["scenes"]), 5)
        for scene, prompt in zip(self.plan["scenes"], bundle["scenes"]):
            self.assertEqual(prompt["message"], scene["subtitle"])
            for field in ("character", "action", "location", "time_of_day", "camera", "lighting", "mood"):
                self.assertTrue(prompt[field])
            self.assertIn("9:16", prompt["prompt"])
            self.assertIn(bundle["common_style"], prompt["prompt"])
            self.assertIn("워터마크", prompt["negative_prompt"])

    def test_mock_writes_pngs_and_renderer_ready_json_without_touching_source(self):
        original = self.source.read_bytes()
        result = run_pipeline(self.source, self.output)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["generated_count"], 5)
        generated = Path(result["generated_script"])
        plan = json.loads(generated.read_text(encoding="utf-8"))
        media = resolve_scene_media(plan, generated)
        self.assertEqual(len(media), 5)
        self.assertTrue(all(item["type"] == "image" for item in media))
        for item in media:
            self.assertEqual(Path(item["path"]).read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(plan["image_generation"]["mode"], "mock")
        self.assertEqual(self.source.read_bytes(), original)

    def test_successful_images_are_reused_unchanged(self):
        run_pipeline(self.source, self.output)
        before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in (self.output / "images").glob("*.png")}
        result = run_pipeline(self.source, self.output)
        self.assertEqual(result["generated_count"], 0)
        self.assertEqual(result["reused_count"], 5)
        for path, (raw, mtime) in before.items():
            self.assertEqual(path.read_bytes(), raw)
            self.assertEqual(path.stat().st_mtime_ns, mtime)

    def test_failures_are_reported_and_only_failed_scene_is_retried(self):
        class Flaky(MockImageProvider):
            def __init__(self):
                self.failed = False
                self.calls = []

            def generate(self, request, output):
                self.calls.append(request.scene_id)
                if request.scene_id == 3 and not self.failed:
                    self.failed = True
                    raise RuntimeError("secret-value-must-not-leak")
                return super().generate(request, output)

        provider = Flaky()
        failed = run_pipeline(self.source, self.output, provider)
        self.assertEqual(failed["failed_scene_ids"], [3])
        self.assertFalse((self.output / "script.generated.json").exists())
        report = (self.output / "generation_report.json").read_text(encoding="utf-8")
        self.assertNotIn("secret-value", report)
        before = (self.output / "images/scene_01.png").read_bytes()
        complete = run_pipeline(self.source, self.output, provider, only_failed=True)
        self.assertEqual(provider.calls, [1, 2, 3, 4, 5, 3])
        self.assertEqual(complete["generated_count"], 1)
        self.assertEqual(complete["status"], "complete")
        self.assertEqual((self.output / "images/scene_01.png").read_bytes(), before)

    def test_existing_unowned_image_is_never_overwritten(self):
        (self.output / "images").mkdir(parents=True)
        image = self.output / "images/scene_01.png"
        image.write_bytes(b"original user image")
        with self.assertRaises((ValueError, FileExistsError)):
            run_pipeline(self.source, self.output)
        self.assertEqual(image.read_bytes(), b"original user image")

    def test_tampered_success_path_is_rejected_before_retry(self):
        class FailsThird(MockImageProvider):
            def generate(self, request, output):
                if request.scene_id == 3:
                    raise RuntimeError("test failure")
                return super().generate(request, output)
        run_pipeline(self.source, self.output, FailsThird())
        report_path = self.output / "generation_report.json"
        report = json.loads(report_path.read_text(encoding="utf-8"))
        report["scenes"][0]["image_path"] = "images/scene_02.png"
        report_path.write_text(json.dumps(report), encoding="utf-8")
        with self.assertRaises(ValueError):
            run_pipeline(self.source, self.output, only_failed=True)
        self.assertFalse((self.output / "images/scene_03.png").exists())
        self.assertFalse((self.output / "script.generated.json").exists())

    def test_changed_successful_image_is_not_regenerated(self):
        run_pipeline(self.source, self.output)
        image = self.output / "images/scene_02.png"
        image.write_bytes(b"modified externally")
        with self.assertRaises(ValueError):
            run_pipeline(self.source, self.output)
        self.assertEqual(image.read_bytes(), b"modified externally")

    def test_only_failed_requires_previous_report(self):
        with self.assertRaises(ValueError):
            run_pipeline(self.source, self.output, only_failed=True)
        self.assertFalse(self.output.exists())

    def test_dry_run_never_calls_provider_or_writes_files(self):
        class NeverCall(MockImageProvider):
            def generate(self, request, output):
                raise AssertionError("dry-run called provider")
        result = run_pipeline(self.source, self.output, NeverCall(), dry_run=True)
        self.assertEqual(result["status"], "dry_run")
        self.assertEqual(len(result["prompts"]["scenes"]), 5)
        self.assertFalse(self.output.exists())

    def test_changed_source_requires_fresh_output_folder(self):
        run_pipeline(self.source, self.output)
        changed = create_plan("퇴근 후 산책")
        self.source.write_text(json.dumps(changed), encoding="utf-8")
        with self.assertRaises(ValueError):
            run_pipeline(self.source, self.output)

    def test_invalid_json_and_output_paths_are_rejected_without_writes(self):
        self.source.write_text("{broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            run_pipeline(self.source, self.output)
        self.assertFalse(self.output.exists())
        for value in ([], {"schema_version": 99}):
            self.source.write_text(json.dumps(value), encoding="utf-8")
            with self.assertRaises(ValueError):
                run_pipeline(self.source, self.output)
        self.source.write_text(json.dumps(self.plan), encoding="utf-8")
        with self.assertRaises(ValueError):
            run_pipeline(self.source, JOBS_ROOT.parent / "output")

    def test_external_provider_is_rejected_before_call_or_writes(self):
        class External(MockImageProvider):
            uses_network = True
            def generate(self, request, output):
                raise AssertionError("external provider called")
        with self.assertRaises(ValueError):
            run_pipeline(self.source, self.output, External())
        self.assertFalse(self.output.exists())

    def test_existing_media_refs_survive_in_source_but_not_conflict_in_result(self):
        plan = copy.deepcopy(self.plan)
        plan["scenes"][0]["video_path"] = "my-original.mp4"
        self.source.write_text(json.dumps(plan), encoding="utf-8")
        result = run_pipeline(self.source, self.output)
        generated = json.loads(Path(result["generated_script"]).read_text(encoding="utf-8"))
        self.assertNotIn("video_path", generated["scenes"][0])
        self.assertEqual(json.loads(self.source.read_text(encoding="utf-8"))["scenes"][0]["video_path"], "my-original.mp4")

    def test_provider_contract_is_abstract(self):
        with self.assertRaises(TypeError):
            BaseImageProvider()


if __name__ == "__main__":
    unittest.main()
