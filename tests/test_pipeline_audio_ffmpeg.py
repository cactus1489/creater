"""Full CLI + FFmpeg audio wiring, using temporary test tones only."""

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


@unittest.skipUnless(os.environ.get("SUNNY_TEST_FFMPEG"), "Set SUNNY_TEST_FFMPEG for synthetic pipeline audio")
class PipelineAudioFFmpegTests(unittest.TestCase):
    def setUp(self):
        jobs = tempfile.TemporaryDirectory(dir=JOBS_ROOT)
        output = tempfile.TemporaryDirectory(dir=OUTPUT_ROOT)
        self.addCleanup(jobs.cleanup)
        self.addCleanup(output.cleanup)
        self.jobs, self.output = Path(jobs.name), Path(output.name)
        self.ffmpeg = Path(os.environ["SUNNY_TEST_FFMPEG"])
        self.ffprobe = self.ffmpeg.with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        self.fixture = self.jobs / "fixtures"
        self.fixture.mkdir()

    def cli(self, *args, fault=False):
        bootstrap = """
import sys,runpy
import os
from pathlib import Path
from unittest.mock import patch
import app.pipeline.state_store as store
store.RUNS_ROOT=Path(sys.argv[1]); store.RENDERS_ROOT=Path(sys.argv[2])
def trace_io(function, label):
    def call(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except PermissionError as error:
            print('TEST_FILE_IO',label,Path(args[-1]).name,getattr(error,'winerror',None),file=sys.stderr)
            raise
    return call
os.replace=trace_io(os.replace,'replace')
os.link=trace_io(os.link,'link')
for name in ('socket.socket','socket.create_connection','socket.getaddrinfo','urllib.request.urlopen'):
    patch(name,side_effect=AssertionError('NETWORK_FORBIDDEN')).start()
"""
        if fault:
            bootstrap += """
import app.pipeline.stages as stages
render=stages.render_script
def fail_after_mix(*args,**kwargs):
    result=render(*args,**kwargs)
    raise OSError('injected failure after publishing MP4')
stages.render_script=fail_after_mix
"""
        bootstrap += "sys.argv=['app.pipeline',*sys.argv[3:]]; runpy.run_module('app.pipeline',run_name='__main__')"
        result = subprocess.run([sys.executable, "-B", "-c", bootstrap, str(self.jobs), str(self.output),
                                 *args, "--json"], capture_output=True, text=True, encoding="utf-8", timeout=180)
        self.assertNotIn("NETWORK_FORBIDDEN", result.stderr)
        return result, json.loads(result.stdout)

    def config(self, roles):
        settings = {"music_fade_out_seconds": 0.5}
        for index, role in enumerate(roles):
            name = f"MOCK_{role}.wav"
            run_tool([str(self.ffmpeg), "-v", "error", "-nostdin", "-n", "-f", "lavfi", "-i",
                      f"sine=frequency={440+440*index}:sample_rate=48000:duration=1", str(self.fixture/name)])
            settings[role] = name
        path = self.fixture / "audio.json"
        path.write_text(json.dumps(settings), encoding="utf-8")
        return path

    def exercise(self, roles, fault=False):
        config = self.config(roles)
        source_before = {p:hashlib.sha256(p.read_bytes()).hexdigest() for p in self.fixture.iterdir()}
        args = ("run", "--run-id", "signal", "--topic", "작은 산책 습관", "--duration", "20",
                "--mode", "local-mock", "--ffmpeg", str(self.ffmpeg), "--audio-config", str(config))
        command, report = self.cli(*args, fault=fault)
        if fault:
            self.assertEqual(command.returncode, 1, command.stderr)
            self.assertEqual(report["status"], "failed")
            self.assertEqual(report["error"]["stage"], "render", report)
            video = self.output / "signal/render-001/reel.mp4"
            self.assertTrue(video.is_file(), {"report": report, "stderr": command.stderr})
            before = (hashlib.sha256(video.read_bytes()).hexdigest(), video.stat().st_mtime_ns)
            command, report = self.cli("resume", "--run-id", "signal")
            self.assertEqual(before, (hashlib.sha256(video.read_bytes()).hexdigest(), video.stat().st_mtime_ns))
        self.assertEqual(command.returncode, 0, command.stderr + command.stdout)
        self.assertEqual(report["status"], "completed")
        self.assertTrue(report["audio"])
        self.assertEqual({row["role"] for row in report["audio_inputs"]}, set(roles))
        self.assertEqual(report["audio_validation"]["audio_codec"], "aac")
        video = Path(report["final_video"])
        data = json.loads(run_tool([str(self.ffprobe), "-v", "error", "-show_streams", "-show_format", "-of", "json", str(video)]))
        self.assertEqual(validate_render_probe(data, 20, expect_audio=True)["audio_channels"], 2)
        run_tool([str(self.ffmpeg), "-v", "error", "-xerror", "-nostdin", "-i", str(video),
                  "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"])
        result = json.loads((self.jobs / "signal/result.json").read_text(encoding="utf-8"))
        self.assertTrue(result["audio"])
        self.assertEqual(result["audio_inputs"], report["audio_inputs"])
        self.assertLessEqual(result["audio_video_duration_difference_seconds"], 0.1)
        before = (hashlib.sha256(video.read_bytes()).hexdigest(), video.stat().st_mtime_ns)
        command, repeated = self.cli(*args)
        self.assertEqual(command.returncode, 0, command.stderr)
        self.assertEqual(repeated["steps"]["render"]["attempts"], report["steps"]["render"]["attempts"])
        self.assertEqual(before, (hashlib.sha256(video.read_bytes()).hexdigest(), video.stat().st_mtime_ns))
        self.assertEqual(source_before, {p:hashlib.sha256(p.read_bytes()).hexdigest() for p in self.fixture.iterdir()})

    def test_cli_voice_only(self):
        self.exercise(("voice",))

    def test_cli_music_only(self):
        self.exercise(("background_music",))

    def test_cli_mixed_audio_resumes_after_mp4_publication_failure(self):
        self.exercise(("voice", "background_music"), fault=True)

    def test_cli_corrupt_audio_rejected_before_job_creation(self):
        (self.fixture / "bad.wav").write_bytes(b"not audio")
        config = self.fixture / "audio.json"
        config.write_text('{"voice":"bad.wav"}', encoding="utf-8")
        result, _ = self.cli("run", "--run-id", "bad", "--topic", "습관", "--ffmpeg", str(self.ffmpeg),
                              "--audio-config", str(config))
        self.assertEqual(result.returncode, 1)
        self.assertFalse((self.jobs / "bad").exists())
        self.assertFalse((self.output / "bad").exists())


if __name__ == "__main__":
    unittest.main()
