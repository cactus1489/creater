"""Local renderer boundary tests; no external services or packages."""

import copy
from pathlib import Path
import tempfile
import unittest

from app.editor.local_reel import PROJECT_ROOT, render_reel, resolve_tool, validate_probe


def valid_probe():
    return {
        "streams": [{"codec_type": "video", "codec_name": "h264", "width": 1080,
                     "height": 1920, "pix_fmt": "yuv420p", "avg_frame_rate": "30/1"}],
        "format": {"duration": "15.000000"},
    }


class ProbeTests(unittest.TestCase):
    def test_accepts_expected_video(self):
        result = validate_probe(valid_probe())
        self.assertEqual(result["duration_seconds"], 15.0)
        self.assertEqual((result["width"], result["height"]), (1080, 1920))

    def test_rejects_wrong_video_properties(self):
        for field, value in (("width", 1920), ("height", 1080),
                             ("codec_name", "mpeg4"), ("pix_fmt", "yuv444p")):
            with self.subTest(field=field):
                data = valid_probe()
                data["streams"][0][field] = value
                with self.assertRaises(ValueError):
                    validate_probe(data)

    def test_rejects_missing_video_stream(self):
        for streams in ([], [{"codec_type": "audio"}]):
            data = valid_probe()
            data["streams"] = streams
            with self.assertRaises(ValueError):
                validate_probe(data)

    def test_rejects_invalid_duration(self):
        for duration in ("0", "14.8", "15.2", "NaN", "inf", "bad", None):
            with self.subTest(duration=duration):
                data = valid_probe()
                data["format"]["duration"] = duration
                with self.assertRaises(ValueError):
                    validate_probe(data)

    def test_does_not_modify_probe_data(self):
        data = valid_probe()
        before = copy.deepcopy(data)
        validate_probe(data)
        self.assertEqual(data, before)


class PathTests(unittest.TestCase):
    def test_missing_executable_is_reported(self):
        with self.assertRaises(FileNotFoundError):
            resolve_tool(str(PROJECT_ROOT / "missing-ffmpeg.exe"))

    def test_existing_output_is_preserved_before_tool_execution(self):
        with tempfile.TemporaryDirectory(dir=PROJECT_ROOT / "output") as directory:
            output = Path(directory) / "existing.mp4"
            output.write_bytes(b"existing private result")
            with self.assertRaises(FileExistsError):
                render_reel(output, "missing-ffmpeg.exe", None, Path("missing.ttf"))
            self.assertEqual(output.read_bytes(), b"existing private result")

    def test_refuses_output_outside_project_output(self):
        with self.assertRaises(ValueError):
            render_reel(PROJECT_ROOT / "forbidden.mp4", "missing", None, Path("missing.ttf"))
        self.assertFalse((PROJECT_ROOT / "forbidden.mp4").exists())


if __name__ == "__main__":
    unittest.main()
