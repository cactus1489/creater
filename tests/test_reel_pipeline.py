"""Local-only orchestration contracts using synthetic fixtures and fault injection."""

from contextlib import ExitStack, redirect_stdout
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from app.editor.local_reel import DEFAULT_FONT, OUTPUT_ROOT
from app.editor.script_reel import build_ass, load_script
from app.editor.scene_media import resolve_scene_media
from app.planner.reel_plan import JOBS_ROOT
from app.flow.state_store import file_lock, StoreBusy
from app.pipeline.runner import run, resume, status
from app.pipeline.models import STAGES
from app.pipeline.state_store import PipelineStore
from app.pipeline import stages


class PipelineTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        source = self.stack.enter_context(tempfile.TemporaryDirectory(dir=JOBS_ROOT))
        output = self.stack.enter_context(tempfile.TemporaryDirectory(dir=OUTPUT_ROOT))
        self.stack.enter_context(patch("app.pipeline.state_store.RUNS_ROOT", Path(source)))
        self.stack.enter_context(patch("app.pipeline.state_store.RENDERS_ROOT", Path(output)))
        self.network = []
        def forbidden(*args, **kwargs):
            self.network.append(True)
            raise AssertionError("NETWORK_FORBIDDEN")
        for name in ("socket.socket", "socket.create_connection", "socket.getaddrinfo", "urllib.request.urlopen"):
            self.stack.enter_context(patch(name, side_effect=forbidden))
        for method in ("load_profile", "load_reference_set", "load_consent"):
            self.stack.enter_context(patch(f"app.identity.store.SubjectStore.{method}", side_effect=AssertionError("NO_PERSONAL_DATA")))
        self.stack.enter_context(patch("app.image_generator.pipeline.select_provider", side_effect=AssertionError("NO_PROVIDER_SELECTION")))
        self.stack.enter_context(patch.dict("os.environ", {"SUNNY_IMAGE_PROVIDER": "gemini"}))
        self.renders = []
        def fake_render(script, ffmpeg, ffprobe=None, font=DEFAULT_FONT, job_dir=None, **kwargs):
            self.renders.append(job_dir)
            job_dir.mkdir(parents=True)
            (job_dir / "script.json").write_bytes(script.read_bytes())
            plan, _ = load_script(script)
            (job_dir / "subtitles.ass").write_text(build_ass(plan), encoding="utf-8")
            (job_dir / "media_manifest.json").write_text(json.dumps({"source_script": str(script),
                "scenes": resolve_scene_media(plan, script)}), encoding="utf-8")
            (job_dir / "reel.mp4").write_bytes(b"synthetic renderer boundary fixture")
            return {"output": str(job_dir / "reel.mp4"), "audio": False}
        self.stack.enter_context(patch("app.pipeline.stages.render_script", side_effect=fake_render))
        self.stack.enter_context(patch("app.pipeline.stages.verify_video", return_value={"audio": False, "duration_seconds": 20,
                                        "width": 1080, "height": 1920, "full_decode_passed": True}))

    def tearDown(self):
        self.assertEqual(self.network, [])

    def start(self, run_id="sample", **kwargs):
        return run(run_id, "퇴근 후 작은 산책 습관", 20, ffmpeg=sys.executable, ffprobe=sys.executable, **kwargs)

    def test_normal_completion_provenance_and_default_silent(self):
        result = self.start()
        self.assertEqual(result["status"], "completed")
        store = PipelineStore("sample")
        report = json.loads((store.root / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(report["media_source"], "mock_image_provider")
        self.assertEqual(report["flow_source"], "fake_flow_metadata_only")
        self.assertFalse(report["audio"])
        flow = json.loads((store.root / "flow_results.json").read_text(encoding="utf-8"))
        self.assertEqual(len(flow["jobs"]), 5)
        self.assertTrue(all(row["not_media"] for row in flow["jobs"]))
        self.assertTrue(Path(result["final_video"]).is_file())
        self.assertEqual(len(self.renders), 1)

    def test_completed_run_and_resume_do_not_repeat_stages_or_write_state(self):
        first = self.start()
        store = PipelineStore("sample")
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in store.root.rglob("*") if p.is_file()}
        with patch("app.pipeline.stages.execute", side_effect=AssertionError("NO_REPEAT")):
            self.assertEqual(self.start()["final_video"], first["final_video"])
            self.assertEqual(resume("sample")["status"], "completed")
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in before})

    def test_each_stage_failure_resumes_without_repeating_completed_stages(self):
        execute = stages.execute
        for index, name in enumerate(STAGES):
            run_id = f"failure_{index}"
            calls = []
            def fail_stage(stage, context):
                calls.append(stage)
                if stage == name:
                    raise RuntimeError("private-value-must-not-leak")
                return execute(stage, context)
            with patch("app.pipeline.stages.execute", side_effect=fail_stage):
                self.assertEqual(self.start(run_id)["status"], "failed")
            saved = PipelineStore(run_id).path.read_text(encoding="utf-8")
            self.assertNotIn("private-value", saved)
            later_calls = []
            def record(stage, context):
                later_calls.append(stage)
                return execute(stage, context)
            with patch("app.pipeline.stages.execute", side_effect=record):
                recovered = resume(run_id)
                self.assertEqual(recovered["status"], "completed", f"{name}: {recovered}")
            self.assertFalse(set(later_calls) & set(STAGES[:index]))

    def test_output_tampering_blocks_without_overwriting(self):
        self.start()
        store = PipelineStore("sample")
        target = store.root / "media/images/scene_01.png"
        target.write_bytes(b"changed externally")
        result = resume("sample")
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(target.read_bytes(), b"changed externally")
        self.assertEqual(len(self.renders), 1)

    def test_changed_input_and_invalid_mode_are_rejected(self):
        self.start()
        with self.assertRaises(ValueError):
            run("sample", "다른 주제", 20, ffmpeg=sys.executable, ffprobe=sys.executable)
        with self.assertRaises(ValueError):
            self.start("live", mode="google-flow")
        self.assertFalse(PipelineStore("live").root.exists())

    def test_concurrent_run_is_rejected_and_lock_file_preserved(self):
        store = PipelineStore("sample")
        with file_lock(store.lock):
            with self.assertRaises(StoreBusy):
                self.start()
        self.assertTrue(store.lock.exists())
        self.assertEqual(self.start()["status"], "completed")

    def test_unknown_submission_waits_without_resubmission(self):
        self.assertEqual(self.start(fake_scenario="unknown")["status"], "waiting")
        store = PipelineStore("sample")
        before = store.flow_store.read_snapshot()
        self.assertEqual(resume("sample")["status"], "waiting")
        after = store.flow_store.read_snapshot()
        self.assertEqual(sum(j.attempts for j in before.values()), sum(j.attempts for j in after.values()))
        self.assertEqual(self.renders, [])

    def test_download_failure_reuses_existing_operation(self):
        self.assertEqual(self.start(fake_scenario="download_failed")["status"], "waiting")
        for _ in range(6):
            result = resume("sample")
            if result["status"] == "completed":
                break
        self.assertEqual(result["status"], "completed")
        self.assertTrue(all(j.attempts == 1 for j in PipelineStore("sample").flow_store.read_snapshot().values()))

    def test_render_state_save_failure_recovers_existing_mp4(self):
        save = PipelineStore.save
        failed = []
        def lose_completion(store, document):
            if document["steps"]["render"]["status"] == "completed" and not failed:
                failed.append(True)
                raise OSError("simulated state save failure")
            return save(store, document)
        with patch.object(PipelineStore, "save", new=lose_completion):
            self.assertEqual(self.start()["status"], "failed")
        self.assertEqual(len(self.renders), 1)
        self.assertEqual(resume("sample")["status"], "completed")
        self.assertEqual(len(self.renders), 1)

    def test_each_completion_checkpoint_loss_uses_immutable_receipt(self):
        save = PipelineStore.save
        for index, name in enumerate(STAGES):
            lost = []
            def fail_once(store, document):
                if document["steps"][name]["status"] == "completed" and not lost:
                    lost.append(True)
                    raise OSError("checkpoint lost")
                return save(store, document)
            run_id = f"checkpoint_{index}"
            with patch.object(PipelineStore, "save", new=fail_once):
                self.assertEqual(self.start(run_id)["status"], "failed")
            execute = stages.execute
            calls = []
            def record(stage, context):
                calls.append(stage)
                return execute(stage, context)
            with patch("app.pipeline.stages.execute", side_effect=record):
                recovered = resume(run_id)
                self.assertEqual(recovered["status"], "completed", f"{name}: {recovered}")
            self.assertNotIn(name, calls)

    def test_missing_receipt_after_render_is_recovered_by_validation(self):
        execute = stages.execute
        def crash_after_render(name, context):
            paths = execute(name, context)
            if name == "render":
                raise RuntimeError("after mp4 before receipt")
            return paths
        with patch("app.pipeline.stages.execute", side_effect=crash_after_render):
            self.assertEqual(self.start()["status"], "failed")
        self.assertEqual(resume("sample")["status"], "completed")
        self.assertEqual(len(self.renders), 1)

    def test_stale_image_lock_is_not_deleted(self):
        execute = stages.execute
        def leave_lock(name, context):
            if name == "images":
                folder = context.store.root / "media"
                folder.mkdir()
                (folder / ".generation.lock").write_text("unknown owner", encoding="utf-8")
            return execute(name, context)
        with patch("app.pipeline.stages.execute", side_effect=leave_lock):
            self.assertEqual(self.start()["status"], "blocked")
        self.assertEqual(resume("sample")["status"], "blocked")
        self.assertTrue((PipelineStore("sample").root / "media/.generation.lock").exists())

    def test_unsealed_render_with_changed_subtitle_is_not_adopted(self):
        execute = stages.execute
        def fail_after_render(name, context):
            result = execute(name, context)
            if name == "render":
                raise RuntimeError("after publication")
            return result
        with patch("app.pipeline.stages.execute", side_effect=fail_after_render):
            self.assertEqual(self.start()["status"], "failed")
        folder = self.renders[0]
        (folder / "subtitles.ass").write_text("changed subtitle", encoding="utf-8")
        self.assertEqual(resume("sample")["status"], "blocked")
        self.assertEqual(len(self.renders), 1)
        self.assertEqual((folder / "subtitles.ass").read_text(encoding="utf-8"), "changed subtitle")

    def test_partial_render_attempt_is_preserved_and_new_attempt_is_used(self):
        def partial(*args, job_dir=None, **kwargs):
            job_dir.mkdir(parents=True)
            (job_dir / "partial.txt").write_text("keep", encoding="utf-8")
            raise RuntimeError("interrupted before mp4")
        with patch("app.pipeline.stages.render_script", side_effect=partial):
            self.assertEqual(self.start()["status"], "failed")
        store = PipelineStore("sample")
        first = store.artifact_path(store.read()["steps"]["render"]["work"])
        self.assertEqual(resume("sample")["status"], "completed")
        self.assertEqual((first / "partial.txt").read_text(encoding="utf-8"), "keep")
        self.assertNotEqual(self.renders[-1], first)

    def test_final_completion_state_failure_is_recoverable(self):
        save = PipelineStore.save
        def lose_final(store, document):
            if document["status"] == "completed":
                raise OSError("last state write failed")
            return save(store, document)
        with patch.object(PipelineStore, "save", new=lose_final), self.assertRaises(OSError):
            self.start()
        with patch("app.pipeline.stages.execute", side_effect=AssertionError("NO_REEXECUTION")):
            self.assertEqual(resume("sample")["status"], "completed")
        self.assertEqual(len(self.renders), 1)

    def test_missing_or_changed_completed_receipt_stays_blocked(self):
        for index, content in enumerate((None, b"{changed")):
            run_id = f"receipt_{index}"
            self.start(run_id)
            receipt = PipelineStore(run_id).receipt_path("plan")
            if content is None:
                receipt.unlink()
            else:
                receipt.write_bytes(content)
            for _ in range(2):
                with patch("app.pipeline.stages.execute", side_effect=AssertionError("NO_REGENERATION")):
                    self.assertEqual(resume(run_id)["status"], "blocked")
            self.assertEqual(receipt.read_bytes() if receipt.exists() else None, content)

    def test_quota_block_can_resume_on_next_day_without_raising_limit(self):
        self.start()
        result = run("next", "아침 챙겨 먹기", 20, ffmpeg=sys.executable, ffprobe=sys.executable)
        self.assertEqual(result["status"], "blocked")
        tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
        with patch("app.flow.engine.datetime") as clock:
            clock.now.return_value = tomorrow
            self.assertEqual(resume("next")["status"], "completed")
        self.assertTrue(all(j.attempts == 1 for j in PipelineStore("next").flow_store.read_snapshot().values()))

    def test_inflight_block_resumes_after_other_operation_completes(self):
        from app.flow.engine import FlowEngine
        from app.flow.fake_adapter import FakeFlowAdapter
        from app.flow.models import GenerationSettings, TaskSpec
        from app.flow.policy import PriceRule, DailyLimits, RunApproval
        store = PipelineStore("sample")
        yesterday = datetime.now(timezone.utc) - timedelta(days=1)
        task = TaskSpec("other", yesterday.date().isoformat(), 1, "f"*64, ("e"*64,), GenerationSettings("fake-image-v1", "image"))
        store.flow_store.register(task, now=yesterday)
        engine = FlowEngine(store.flow_store, FakeFlowAdapter(store.flow_root / "backend", scenario="delayed"),
                            rules=[PriceRule("fake-image-v1", "image", "2", source="synthetic_fixture")],
                            limits=DailyLimits(5, "10"), clock=lambda: yesterday)
        approval = RunApproval(task.input_key, True, True, True, "google_flow",
                               ("reference_upload", "image_generation"), "synthetic_only")
        engine.tick("other", approval)
        self.assertEqual(self.start()["status"], "blocked")
        engine.tick("other", approval)
        self.assertEqual(resume("sample")["status"], "completed")

    def test_status_is_read_only_and_missing_or_corrupt_state_is_clear(self):
        with self.assertRaises(ValueError):
            status("missing")
        self.assertFalse(PipelineStore("missing").root.exists())
        self.start()
        store = PipelineStore("sample")
        before = (store.path.read_bytes(), store.path.stat().st_mtime_ns)
        self.assertEqual(status("sample")["status"], "completed")
        self.assertEqual(before, (store.path.read_bytes(), store.path.stat().st_mtime_ns))
        store.path.write_text("{bad", encoding="utf-8")
        with self.assertRaises(ValueError):
            resume("sample")
        self.assertEqual(store.path.read_text(encoding="utf-8"), "{bad")


if __name__ == "__main__":
    unittest.main()
