"""Optional real-FFmpeg regression tests. Set SUNNY_TEST_FFMPEG to opt in."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from app.editor.scene_media import render_media_segments
from app.planner.reel_plan import JOBS_ROOT


@unittest.skipUnless(os.environ.get("SUNNY_TEST_FFMPEG"), "Set SUNNY_TEST_FFMPEG for real media tests")
class RealMediaTests(unittest.TestCase):
    def setUp(self):
        self.ffmpeg = Path(os.environ["SUNNY_TEST_FFMPEG"])
        self.temp = tempfile.TemporaryDirectory(dir=JOBS_ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.scratch = self.root / "render"
        self.scratch.mkdir()

    def frame(self, video, seconds):
        return subprocess.run([str(self.ffmpeg), "-v", "error", "-nostdin", "-ss", str(seconds),
                               "-i", str(video), "-frames:v", "1", "-vf", "scale=64:112",
                               "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"],
                              capture_output=True, check=True, timeout=30).stdout

    def test_video_loops_by_video_length_when_audio_is_longer(self):
        video = self.root / "two-second-video-eight-second-silence.mp4"
        subprocess.run([str(self.ffmpeg), "-v", "error", "-nostdin", "-n", "-f", "lavfi",
                        "-i", "testsrc2=s=640x360:r=24:d=2", "-f", "lavfi", "-t", "8",
                        "-i", "anullsrc=r=48000:cl=mono", "-map", "0:v:0", "-map", "1:a:0",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(video)],
                       capture_output=True, check=True, timeout=60)
        render_media_segments([{"type": "video", "path": str(video), "duration_seconds": 3}],
                              self.ffmpeg, self.scratch)
        first = self.frame(self.scratch / "scene-1.mp4", 0.5)
        repeated = self.frame(self.scratch / "scene-1.mp4", 2.5)
        self.assertEqual(len(first), 64 * 112 * 3)
        self.assertEqual(len(first), len(repeated))
        mean_error = sum(abs(a - b) for a, b in zip(first, repeated)) / len(first)
        self.assertLess(mean_error, 2, f"Video did not repeat at 2 seconds: mean error {mean_error}")

    def test_literal_percent_filename_is_not_an_image_sequence(self):
        image = self.root / "literal_%02d.ppm"
        image.write_bytes(b"P6\n4 4\n255\n" + bytes((50, 110, 160)) * 16)
        render_media_segments([{"type": "image", "path": str(image), "duration_seconds": 1}],
                              self.ffmpeg, self.scratch)
        self.assertEqual(len(self.frame(self.scratch / "scene-1.mp4", 0.5)), 64 * 112 * 3)


if __name__ == "__main__":
    unittest.main()
