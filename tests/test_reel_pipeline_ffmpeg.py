"""Full local CLI path; temporary geometric PNGs, no private material or audio."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from app.editor.local_reel import OUTPUT_ROOT, run_tool
from app.editor.script_reel import validate_render_probe
from app.planner.reel_plan import JOBS_ROOT


@unittest.skipUnless(os.environ.get("SUNNY_TEST_FFMPEG"), "Set SUNNY_TEST_FFMPEG for local pipeline integration")
class PipelineFFmpegTests(unittest.TestCase):
    def test_verifier_rejects_reference_manifest_disguised_as_mp4(self):
        from app.pipeline.stages import verify_video
        ffmpeg = Path(os.environ["SUNNY_TEST_FFMPEG"])
        ffprobe = ffmpeg.with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        with tempfile.TemporaryDirectory(dir=OUTPUT_ROOT) as directory:
            path = Path(directory) / "disguised.mp4"
            path.write_text("ffconcat version 1.0\nfile 'UNDECLARED.mp4'\n", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "not on whitelist") as caught:
                verify_video(path, {"duration": 20, "tools": {"ffmpeg": str(ffmpeg), "ffprobe": str(ffprobe)}})
            self.assertNotIn("UNDECLARED.mp4", str(caught.exception))

    def test_cli_run_resume_status_and_repeat_preserve_verified_silent_mp4(self):
        ffmpeg = Path(os.environ["SUNNY_TEST_FFMPEG"])
        ffprobe = ffmpeg.with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        with tempfile.TemporaryDirectory(dir=JOBS_ROOT) as jobs, tempfile.TemporaryDirectory(dir=OUTPUT_ROOT) as output:
            # Execute the actual module entry point with isolated workspace paths,
            # keeping all CLI production behavior and all native tools unmocked.
            bootstrap = ("import sys,runpy; from pathlib import Path; import app.pipeline.state_store as s; "
                         "s.RUNS_ROOT=Path(sys.argv[1]); s.RENDERS_ROOT=Path(sys.argv[2]); "
                         "sys.argv=['app.pipeline',*sys.argv[3:]]; runpy.run_module('app.pipeline',run_name='__main__')")
            def cli(*args):
                result = subprocess.run([sys.executable, "-B", "-c", bootstrap, jobs, output, *args, "--json"],
                                        capture_output=True, text=True, encoding="utf-8", timeout=180)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                return json.loads(result.stdout)
            args = ("run", "--run-id", "full", "--topic", "퇴근 후 작은 산책 습관", "--duration", "20",
                    "--mode", "local-mock", "--ffmpeg", str(ffmpeg))
            first = cli(*args)
            self.assertEqual(first["status"], "completed")
            video = Path(first["final_video"])
            data = json.loads(run_tool([str(ffprobe), "-v", "error", "-show_streams", "-show_format", "-of", "json", str(video)]))
            self.assertEqual(validate_render_probe(data, 20)["width"], 1080)
            self.assertFalse(any(stream["codec_type"] == "audio" for stream in data["streams"]))
            run_tool([str(ffmpeg), "-v", "error", "-xerror", "-nostdin", "-i", str(video), "-f", "null", "-"])
            paths = [p for root in (Path(jobs), Path(output)) for p in root.rglob("*") if p.is_file()]
            before = {p: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns) for p in paths}
            self.assertEqual(cli(*args)["final_video"], first["final_video"])
            self.assertEqual(cli("resume", "--run-id", "full")["status"], "completed")
            self.assertEqual(cli("status", "--run-id", "full")["status"], "completed")
            after = {p: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns) for p in paths}
            self.assertEqual(before, after)
            self.assertEqual(set(paths), {p for root in (Path(jobs), Path(output)) for p in root.rglob("*") if p.is_file()})


if __name__ == "__main__":
    unittest.main()
