"""Versioned layout, safe ASS and original Pipeline contracts; no network."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from app.editor import layout as l
from app.editor.local_reel import OUTPUT_ROOT
from app.editor.script_reel import build_ass
from app.planner.reel_plan import JOBS_ROOT, create_plan


class LayoutTests(unittest.TestCase):
    def setUp(self):
        self.layout = l.ReelLayout()
        self.plan = create_plan("아침 챙겨 먹기", 24)

    def test_default_canvas_and_safe_area(self):
        self.assertEqual((self.layout.width, self.layout.height), (1080, 1920))
        self.assertEqual(self.layout.safe_rect, l.Rect(64, 180, 818, 1400))

    def test_all_boxes_inside_safe_area_and_separated(self):
        safe = self.layout.safe_rect
        boxes = (self.layout.title.rect, self.layout.image, self.layout.caption.rect)
        for box in boxes:
            self.assertTrue(safe.contains(box))
            self.assertLessEqual(box.right, 1080-self.layout.right_margin-self.layout.right_ui)
        for a, b in ((boxes[0],boxes[1]),(boxes[1],boxes[2]),(boxes[0],boxes[2])):
            self.assertFalse(a.overlaps(b))

    def test_overlap_and_ui_intrusion_are_rejected(self):
        for kwargs in ({"image": l.Rect(64, 400, 818, 1000)}, {"bottom_ui": 500}, {"right_ui": 300}):
            with self.assertRaises(ValueError):
                replace(self.layout, **kwargs)

    def test_wrong_canvas_and_bad_types_rejected(self):
        for kwargs in ({"width":720},{"height":1080},{"top_ui":True},{"left_margin":-1}):
            with self.assertRaises(ValueError):
                replace(self.layout, **kwargs)

    def test_small_text_region_shrinks_without_zero_width_loop(self):
        area=l.TextArea(l.Rect(64,220,56,56),96,16,1)
        self.assertLessEqual(l.fit_text("가",area)["font_size"],18)

    def test_default_json_roundtrip_and_unknown_fields(self):
        self.assertEqual(l.ReelLayout.from_dict(self.layout.to_dict()), self.layout)
        self.assertEqual(l.ReelLayout.from_dict({}), self.layout)
        for value in ({"unknown":0},{"version":True},{"image":{"x":1}}, {"title": {**self.layout.to_dict()["title"],"extra":1}}):
            with self.assertRaises(ValueError):
                l.ReelLayout.from_dict(value)

    def test_title_wraps_without_changing_text(self):
        text = "출근하는 아침에도 작은 습관 하나를 챙겨 볼까요?"
        result = l.fit_text(text, self.layout.title)
        self.assertGreater(len(result["lines"]), 1)
        self.assertEqual("".join(result["lines"]), text)
        self.assertLessEqual(result["height"], self.layout.title.rect.height-24)
        self.assertLessEqual(result["width"], self.layout.title.rect.width-24)

    def test_unbounded_text_fails_instead_of_cutting(self):
        with self.assertRaisesRegex(ValueError,"LAYOUT_TEXT_OVERFLOW"):
            l.fit_text("가"*2000, self.layout.title)

    def test_escaping_ass_commands_remains_enabled(self):
        plan = self.plan
        plan["scenes"][1]["subtitle"] = r"{\pos(0,0)}자막"
        ass = build_ass(plan, layout=self.layout)
        self.assertNotIn(r"{\pos(0,0)}", ass)
        self.assertIn("｛＼pos(0,0)｝자막", ass)

    def test_hook_and_caption_have_separate_ass_layers_and_clip_boxes(self):
        ass = build_ass(self.plan, layout=self.layout)
        self.assertIn("Style: Hook,Malgun Gothic", ass)
        self.assertIn("Dialogue: 2,0:00:00.00,0:00:03.00,Hook", ass)
        self.assertIn("Dialogue: 1,0:00:03.00,0:00:07.00,Subtitle", ass)
        self.assertIn(r"\clip(64,220,882,460)", ass)
        self.assertIn(r"\clip(64,1300,882,1540)", ass)
        for scene in self.plan["scenes"]:
            expected=l.escape_text(scene["subtitle"])
            self.assertIn(expected,ass.replace(r"\N", ""))

    def test_legacy_ass_is_unchanged_without_layout(self):
        ass = build_ass(self.plan)
        self.assertNotIn("Style: Hook",ass)
        self.assertIn("MOCK · 로컬 샘플 / @in_._._sunny",ass)
        self.assertNotIn(r"\clip",ass)

    def test_contain_filter_has_no_crop_or_upscale(self):
        value=l.media_filter(self.layout)
        self.assertIn("force_original_aspect_ratio=decrease",value)
        self.assertIn("min(iw,818)",value)
        self.assertIn("min(ih,760)",value)
        self.assertNotIn("crop=",value)
        self.assertIn("pad=1080:1920",value)

    def test_scene_renderer_receives_the_same_layout(self):
        from app.editor.scene_media import render_media_segments
        with tempfile.TemporaryDirectory(dir=JOBS_ROOT) as directory:
            with patch("app.editor.scene_media.run_tool") as tool:
                render_media_segments([{"type":"image","path":"MOCK.png","duration_seconds":3}],
                                      Path("ffmpeg"),Path(directory),layout=self.layout)
            self.assertIn(l.media_filter(self.layout),tool.call_args.args[0])

    def test_binding_pins_config_and_settings(self):
        with tempfile.TemporaryDirectory(dir=JOBS_ROOT) as directory:
            path=Path(directory)/"layout.json"
            path.write_text("{}",encoding="utf-8")
            binding=l.capture_layout(path)
            self.assertEqual(binding["settings"],self.layout.to_dict())
            self.assertEqual(binding["config_sha256"],hashlib.sha256(path.read_bytes()).hexdigest())
            path.write_text('{"right_ui":120}')
            with self.assertRaisesRegex(ValueError,"PIPELINE_LAYOUT_INPUT_CHANGED"):
                l.assert_current_layout({"layout":binding})

    def test_stored_binding_is_independent_of_current_directory(self):
        with tempfile.TemporaryDirectory(dir=JOBS_ROOT) as directory:
            path=Path(directory)/"layout.json";path.write_text('{}')
            binding=l.capture_layout(path)
            with patch("pathlib.Path.cwd",return_value=JOBS_ROOT):
                l.validate_layout_binding(binding)

    def test_bad_paths_and_duplicate_keys_rejected(self):
        for path in ("https://invalid.invalid/layout.json",r"\\server\share\layout.json"):
            with self.assertRaises(ValueError): l.capture_layout(path)
        with tempfile.TemporaryDirectory(dir=JOBS_ROOT) as directory:
            path=Path(directory)/"layout.json"
            path.write_text('{"version":1,"version":1}')
            with self.assertRaises(ValueError): l.capture_layout(path)


class PipelineLayoutTests(unittest.TestCase):
    def setUp(self):
        import test_reel_pipeline as fixtures
        fixtures.PipelineTests.setUp(self)
        self.layout_config=Path(tempfile.mkdtemp(dir=JOBS_ROOT))/"layout.json"
        self.addCleanup(lambda: self.layout_config.parent.rmdir())
        self.addCleanup(lambda: self.layout_config.unlink(missing_ok=True))
        self.layout_config.write_text("{}",encoding="utf-8")
        from app.pipeline import stages
        old=stages.render_script.side_effect
        def render(*args,**kwargs):
            result=old(*args,**kwargs)
            plan=json.loads(Path(args[0]).read_text(encoding="utf-8"))
            folder=kwargs["job_dir"]
            layout=kwargs.get("layout")
            (folder/"subtitles.ass").write_text(build_ass(plan,layout=layout),encoding="utf-8")
            if layout is not None:
                from app.pipeline.state_store import publish_json
                publish_json(folder/"layout_manifest.json",l.layout_manifest(plan,layout))
            return result
        stages.render_script.side_effect=render

    def start(self):
        from app.pipeline.runner import run
        return run("safe", "아침 챙겨 먹기",24,ffmpeg=sys.executable,ffprobe=sys.executable,
                   layout_config=self.layout_config)

    def test_layout_render_and_resume_preserve_existing_files(self):
        from app.pipeline.runner import resume
        from app.pipeline.state_store import PipelineStore
        result=self.start()
        self.assertEqual(result["status"],"completed",result)
        store=PipelineStore("safe")
        paths=[p for folder in (store.root,store.output) for p in folder.rglob("*") if p.is_file()]
        before={p:(p.read_bytes(),p.stat().st_mtime_ns) for p in paths}
        self.assertEqual(self.start()["status"],"completed")
        self.assertEqual(resume("safe")["status"],"completed")
        self.assertEqual(before,{p:(p.read_bytes(),p.stat().st_mtime_ns) for p in paths})

    def test_changed_layout_blocks_resume_without_replacing_mp4(self):
        from app.pipeline.runner import resume
        result=self.start()
        self.assertEqual(result["status"],"completed",result)
        video=Path(result["final_video"]); before=video.read_bytes()
        self.layout_config.write_text('{"right_ui":120}')
        self.assertEqual(resume("safe")["status"],"blocked")
        self.assertEqual(video.read_bytes(),before)
        with self.assertRaises(ValueError): self.start()

    def test_layout_manifest_tampering_is_detected_by_receipt(self):
        from app.pipeline.runner import resume
        result=self.start()
        self.assertEqual(result["status"],"completed",result)
        video=Path(result["final_video"]); before=video.read_bytes()
        (video.parent/"layout_manifest.json").write_text('{}')
        self.assertEqual(resume("safe")["status"],"blocked")
        self.assertEqual(video.read_bytes(),before)

    def test_invalid_layout_does_not_create_pipeline_state_or_output(self):
        from app.pipeline.state_store import PipelineStore
        self.layout_config.write_text('{"unsupported":true}')
        with self.assertRaises(ValueError): self.start()
        store=PipelineStore("safe")
        self.assertFalse(store.path.exists())
        self.assertFalse(store.output.exists())


if __name__ == "__main__":
    unittest.main()
