"""JSON-to-video boundary tests, independent of FFmpeg installation."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

from app.editor.local_reel import OUTPUT_ROOT, validate_probe
from app.editor.script_reel import (
    build_ass, format_subtitle, load_script, render_script, validate_render_probe,
)
from app.planner.reel_plan import JOBS_ROOT, create_plan, save_plan


def probe(duration="24.000000", fps="30/1"):
    return {"format": {"duration": duration}, "streams": [
        {"codec_type": "video", "codec_name": "h264", "width": 1080,
         "height": 1920, "pix_fmt": "yuv420p", "avg_frame_rate": fps},
    ]}


class TimelineTests(unittest.TestCase):
    def test_probe_accepts_plan_duration_and_keeps_legacy_default(self):
        self.assertEqual(validate_probe(probe(), expected_duration=24)["duration_seconds"], 24)
        with self.assertRaises(ValueError):
            validate_probe(probe())
        self.assertEqual(validate_probe(probe("15.000000"))["duration_seconds"], 15)

    def test_render_probe_rejects_wrong_duration_fps_or_audio(self):
        self.assertEqual(validate_render_probe(probe(), 24)["frame_rate"], "30/1")
        for data in (probe("15"), probe(fps="29/1"), probe(fps="0/0")):
            with self.subTest(data=data), self.assertRaises(ValueError):
                validate_render_probe(data, 24)
        data = probe()
        data["streams"].append({"codec_type": "audio"})
        with self.assertRaises(ValueError):
            validate_render_probe(data, 24)

    def test_ass_uses_json_subtitle_and_custom_scene_times(self):
        plan = create_plan("아침")
        plan["scenes"][0]["subtitle"] = "입력 JSON의 별도 자막"
        start = 0
        for scene, seconds in zip(plan["scenes"], (3, 2, 5, 6, 8)):
            scene.update(start_seconds=start, end_seconds=start + seconds, duration_seconds=seconds)
            start += seconds
        ass = build_ass(plan)
        self.assertIn("0:00:03.00,0:00:05.00", ass)
        self.assertIn("0:00:16.00,0:00:24.00", ass)
        self.assertIn("입력 JSON의 별도 자막", ass.replace("\\N", " "))
        self.assertNotIn("아침, 또 거르셨나요?", ass)
        self.assertIn("Malgun Gothic", ass)

    def test_korean_subtitle_wraps_and_neutralizes_ass_commands(self):
        self.assertEqual(format_subtitle("가" * 20), "가" * 15 + "\\N" + "가" * 5)
        escaped = format_subtitle(r"{\pos(0,0)}자막")
        self.assertNotIn("{", escaped)
        self.assertNotIn("\\pos", escaped)
        self.assertIn("자막", escaped)


class InputAndOutputTests(unittest.TestCase):
    def setUp(self):
        self.input_temp = tempfile.TemporaryDirectory(dir=JOBS_ROOT)
        self.output_temp = tempfile.TemporaryDirectory(dir=OUTPUT_ROOT)
        self.addCleanup(self.input_temp.cleanup)
        self.addCleanup(self.output_temp.cleanup)
        self.source = Path(self.input_temp.name) / "한글 script.json"
        self.plan = create_plan("아침")
        save_plan(self.plan, self.source)
        self.destination = Path(self.output_temp.name) / "new-job"

    def test_load_preserves_input_bytes(self):
        plan, raw = load_script(self.source)
        self.assertEqual(plan, self.plan)
        self.assertEqual(raw, self.source.read_bytes())

    def test_invalid_json_or_timeline_creates_no_output(self):
        for text in ("{broken", json.dumps({"schema_version": 99})):
            self.source.write_text(text, encoding="utf-8")
            with self.assertRaises(ValueError):
                render_script(self.source, "missing-ffmpeg", job_dir=self.destination)
            self.assertFalse(self.destination.exists())

    def test_existing_job_and_mp4_are_preserved(self):
        self.destination.mkdir()
        existing = self.destination / "reel.mp4"
        existing.write_bytes(b"keep existing video")
        with self.assertRaises(FileExistsError):
            render_script(self.source, "missing-ffmpeg", job_dir=self.destination)
        self.assertEqual(existing.read_bytes(), b"keep existing video")

    def test_missing_tools_create_no_job(self):
        with self.assertRaises(FileNotFoundError):
            render_script(self.source, "missing-ffmpeg", job_dir=self.destination)
        self.assertFalse(self.destination.exists())

    def test_missing_font_creates_no_job(self):
        with self.assertRaises(FileNotFoundError):
            render_script(self.source, sys.executable, ffprobe=sys.executable,
                          font=Path(self.input_temp.name) / "missing.ttf", job_dir=self.destination)
        self.assertFalse(self.destination.exists())

    def test_refuses_input_or_output_outside_project_roots(self):
        with self.assertRaises(ValueError):
            load_script(OUTPUT_ROOT / "test_reel.mp4")
        with self.assertRaises(ValueError):
            render_script(self.source, "missing", job_dir=JOBS_ROOT / "forbidden-render")
        self.assertFalse((JOBS_ROOT / "forbidden-render").exists())


if __name__ == "__main__":
    unittest.main()
