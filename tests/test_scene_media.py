"""Scene-media path and missing-file contracts; no FFmpeg dependency."""

import contextlib
import hashlib
import io
from pathlib import Path
import tempfile
import unittest

from app.editor.scene_media import resolve_scene_media
from app.planner.reel_plan import JOBS_ROOT, create_plan


class MediaTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=JOBS_ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.script = self.root / "script.json"
        self.image = self.root / "한글 image.jpg"
        self.image.write_bytes(b"path fixture, not a real photo")
        self.plan = create_plan("아침")
        for scene in self.plan["scenes"]:
            scene["image_path"] = self.image.name

    def test_relative_paths_and_source_hash_without_copying(self):
        before = sorted(self.root.iterdir())
        media = resolve_scene_media(self.plan, self.script)
        self.assertEqual(media[0]["path"], str(self.image.resolve()))
        self.assertEqual(media[0]["type"], "image")
        self.assertEqual(media[0]["sha256"], hashlib.sha256(self.image.read_bytes()).hexdigest())
        self.assertEqual(sorted(self.root.iterdir()), before)

    def test_absolute_video_path_and_scene_duration(self):
        video = self.root / "clip.mp4"
        video.write_bytes(b"path fixture")
        self.plan["scenes"][2].pop("image_path")
        self.plan["scenes"][2]["video_path"] = str(video)
        media = resolve_scene_media(self.plan, self.script)
        self.assertEqual(media[2]["type"], "video")
        self.assertEqual(media[2]["duration_seconds"], 6)

    def test_missing_media_reports_all_scene_ids_and_expected_paths(self):
        for scene in self.plan["scenes"]:
            scene.pop("image_path")
        with self.assertRaises(FileNotFoundError) as caught:
            resolve_scene_media(self.plan, self.script)
        for index in range(1, 6):
            self.assertIn(f"장면 {index}", str(caught.exception))
            self.assertIn(f"scene_{index:02}.jpg", str(caught.exception))

    def test_missing_declared_file_is_named(self):
        self.plan["scenes"][1]["image_path"] = "missing.jpg"
        with self.assertRaises(FileNotFoundError) as caught:
            resolve_scene_media(self.plan, self.script)
        self.assertIn(str(self.root / "missing.jpg"), str(caught.exception))
        self.assertIn("장면 2", str(caught.exception))

    def test_fallback_requires_explicit_permission_and_warns(self):
        self.plan["scenes"][0].pop("image_path")
        stream = io.StringIO()
        with contextlib.redirect_stderr(stream):
            media = resolve_scene_media(self.plan, self.script, allow_color_fallback=True)
        self.assertEqual(media[0]["type"], "color")
        self.assertIn("경고", stream.getvalue())
        self.assertIn("장면 1", stream.getvalue())
        self.assertEqual(media[1]["type"], "image")

    def test_conflicting_image_and_video_is_rejected(self):
        self.plan["scenes"][0]["video_path"] = "clip.mp4"
        with self.assertRaises(ValueError):
            resolve_scene_media(self.plan, self.script)

    def test_external_or_url_sources_are_rejected_even_with_fallback(self):
        for value in ("https://example.com/photo.jpg", str(JOBS_ROOT.parent.parent / "outside.jpg")):
            self.plan["scenes"][0]["image_path"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                resolve_scene_media(self.plan, self.script, allow_color_fallback=True)

    def test_wrong_extension_and_nonstring_path_are_rejected(self):
        for value in (123, {"path": "photo.jpg"}, "settings.env", "clip.mp4"):
            self.plan["scenes"][0]["image_path"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                resolve_scene_media(self.plan, self.script)


if __name__ == "__main__":
    unittest.main()
