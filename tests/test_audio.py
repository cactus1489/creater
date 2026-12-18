"""Explicit local audio only; integration fixtures are synthetic sine waves."""

from array import array
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from app.editor.audio import AudioSettings, load_audio_settings, resolve_audio_inputs, audio_arguments, validate_audio_probe
from app.editor.local_reel import OUTPUT_ROOT, run_tool
from app.editor.script_reel import render_script, validate_render_probe
from app.planner.reel_plan import JOBS_ROOT, create_plan, save_plan


class AudioTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=JOBS_ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.script = self.root / "script.json"

    def test_settings_defaults_and_external_config_with_cli_override(self):
        config = self.root / "audio.json"
        config.write_text(json.dumps({"voice": "mock.wav", "music_volume": 0.2,
                                     "music_fade_out_seconds": 1}), encoding="utf-8")
        settings, base = load_audio_settings(self.script, config, voice="override.wav")
        self.assertEqual((settings.voice, settings.music_volume, settings.voice_volume), ("override.wav", 0.2, 1.0))
        self.assertEqual(base, self.root)
        self.assertEqual(load_audio_settings(self.script)[0], AudioSettings())

    def test_invalid_settings_are_rejected(self):
        for values in ({"music_volume": -1}, {"voice_volume": float("nan")},
                       {"music_fade_out_seconds": -1}, {"voice_volume": True},
                       {"duration_tolerance_seconds": 0}, {"voice": 2}):
            with self.subTest(values=values), self.assertRaises(ValueError):
                AudioSettings(**values)
        config = self.root / "audio.json"
        for raw in ("{bad", "[]", '{"unknown": 1}'):
            config.write_text(raw, encoding="utf-8")
            with self.assertRaises(ValueError):
                load_audio_settings(self.script, config)

    def test_local_audio_path_policy_blocks_urls_external_missing_and_wrong_type(self):
        for name in ("https://example.com/a.wav", "file:mock.wav", r"\\server\a.wav",
                     str(JOBS_ROOT.parent.parent / "outside.wav"), "missing.wav", "playlist.m3u"):
            with self.subTest(name=name), self.assertRaises((ValueError, FileNotFoundError)):
                resolve_audio_inputs(AudioSettings(voice=name), self.root, Path("unused-ffprobe"))

    def test_silent_arguments_remain_an_and_have_no_inputs(self):
        inputs, options = audio_arguments([], AudioSettings(), 20)
        self.assertEqual(inputs, [])
        self.assertEqual(options, ["-an"])

    def test_audio_probe_requires_one_stream_and_finite_aligned_durations(self):
        def data(audio_duration="20", video_duration="20", start="0"):
            return {"streams": [{"codec_type": "video", "duration": video_duration, "start_time": "0"},
                                {"codec_type": "audio", "codec_name": "aac", "duration": audio_duration,
                                 "start_time": start, "sample_rate": "48000", "channels": 2}]}
        self.assertEqual(validate_audio_probe(data(), 20, 0.1)["audio_codec"], "aac")
        for probe in ({"streams": []}, data("nan"), data("19"), data("20", "19"), data(start="1")):
            with self.subTest(probe=probe), self.assertRaises(ValueError):
                validate_audio_probe(probe, 20, 0.1)

    def test_optional_audio_validation_preserves_silent_contract(self):
        data = {"format": {"duration": "20"}, "streams": [
            {"codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920,
             "pix_fmt": "yuv420p", "avg_frame_rate": "30/1", "duration": "20", "start_time": "0"},
            {"codec_type": "audio", "codec_name": "aac", "duration": "20", "start_time": "0",
             "sample_rate": "48000", "channels": 2}]}
        with self.assertRaises(ValueError):
            validate_render_probe(data, 20)
        self.assertEqual(validate_render_probe(data, 20, expect_audio=True)["audio_codec"], "aac")
        data["streams"].pop()
        with self.assertRaises(ValueError):
            validate_render_probe(data, 20, expect_audio=True)


@unittest.skipUnless(os.environ.get("SUNNY_TEST_FFMPEG"), "Set SUNNY_TEST_FFMPEG for synthetic audio integration")
class AudioIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=JOBS_ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.ffmpeg = Path(os.environ["SUNNY_TEST_FFMPEG"])
        self.ffprobe = self.ffmpeg.with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")

    def tone(self, name, frequency, duration):
        path = self.root / name
        run_tool([str(self.ffmpeg), "-v", "error", "-nostdin", "-n", "-f", "lavfi", "-i",
                  f"sine=frequency={frequency}:sample_rate=48000:duration={duration}", str(path)])
        return path

    def probe(self, path):
        return json.loads(run_tool([str(self.ffprobe), "-v", "error", "-show_streams", "-show_format",
                                    "-of", "json", str(path)]))

    def render(self, settings, name):
        records = resolve_audio_inputs(settings, self.root, self.ffprobe)
        inputs, options = audio_arguments(records, settings, 2)
        output = self.root / name
        run_tool([str(self.ffmpeg), "-v", "error", "-nostdin", "-n", "-f", "lavfi", "-i",
                  "color=s=160x284:r=30:d=2", *inputs, "-map", "0:v:0", *options,
                  "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(output)])
        probe = self.probe(output)
        if records:
            validate_audio_probe(probe, 2, 0.1)
        run_tool([str(self.ffmpeg), "-v", "error", "-xerror", "-nostdin", "-i", str(output),
                  "-map", "0:v:0", "-map", "0:a:0?", "-f", "null", "-"])
        return output, probe

    def samples(self, path, start, duration):
        result = subprocess.run([str(self.ffmpeg), "-v", "error", "-nostdin", "-ss", str(start),
                                 "-i", str(path), "-t", str(duration), "-map", "0:a:0", "-ar", "8000",
                                 "-ac", "1", "-f", "f32le", "pipe:1"], capture_output=True, check=True, timeout=30)
        values = array("f")
        values.frombytes(result.stdout)
        self.assertGreater(len(values), 0)
        return values

    def rms(self, values):
        return math.sqrt(sum(x*x for x in values) / len(values))

    def test_voice_only_short_input_is_padded_and_source_unchanged(self):
        voice = self.tone("MOCK_voice.wav", 440, 0.5)
        before = hashlib.sha256(voice.read_bytes()).hexdigest()
        output, _ = self.render(AudioSettings(voice=voice.name), "voice.mp4")
        self.assertGreater(self.rms(self.samples(output, 0.1, 0.2)), 0.01)
        self.assertLess(self.rms(self.samples(output, 1, 0.5)), 0.001)
        self.assertEqual(hashlib.sha256(voice.read_bytes()).hexdigest(), before)

    def test_music_only_is_looped_and_fades_out(self):
        music = self.tone("MOCK_music.wav", 880, 0.4)
        output, _ = self.render(AudioSettings(background_music=music.name, music_fade_out_seconds=0.5), "music.mp4")
        middle = self.rms(self.samples(output, 1, 0.2))
        self.assertGreater(middle, 0.005)
        self.assertLess(self.rms(self.samples(output, 1.9, 0.08)), middle * 0.4)

    def test_voice_and_music_keep_voice_louder_and_long_input_is_trimmed(self):
        voice = self.tone("MOCK_voice.wav", 440, 3)
        music = self.tone("MOCK_music.wav", 880, 3)
        output, probe = self.render(AudioSettings(voice=voice.name, background_music=music.name), "mixed.mp4")
        values = self.samples(output, 0.2, 0.5)
        def amplitude(frequency):
            return abs(sum(value * complex(math.cos(2*math.pi*frequency*i/8000),
                                           math.sin(2*math.pi*frequency*i/8000)) for i, value in enumerate(values)))
        self.assertGreater(amplitude(440), amplitude(880) * 3)
        self.assertAlmostEqual(float(probe["format"]["duration"]), 2, delta=0.1)

    def test_no_audio_keeps_silent_render(self):
        _, probe = self.render(AudioSettings(), "silent.mp4")
        self.assertFalse(any(s["codec_type"] == "audio" for s in probe["streams"]))

    def test_invalid_audio_content_is_rejected_before_render(self):
        (self.root / "bad.wav").write_bytes(b"not audio")
        with self.assertRaises((ValueError, RuntimeError)):
            resolve_audio_inputs(AudioSettings(voice="bad.wav"), self.root, self.ffprobe)
        source = self.root / "script.json"
        save_plan(create_plan("작은 습관", duration=20), source)
        with tempfile.TemporaryDirectory(dir=OUTPUT_ROOT) as output:
            destination = Path(output) / "invalid-job"
            with self.assertRaises((ValueError, RuntimeError)):
                render_script(source, str(self.ffmpeg), job_dir=destination, voice="bad.wav",
                              allow_color_fallback=True)
            self.assertFalse(destination.exists())

    def playlist(self):
        self.tone("UNDECLARED_mock.aac", 440, 1)
        path = self.root / "disguised.mp3"
        path.write_text("ffconcat version 1.0\nfile 'UNDECLARED_mock.aac'\n",
                        encoding="utf-8")
        return path

    def test_renamed_playlist_is_rejected_before_probe_reads_segments(self):
        playlist = self.playlist()
        with self.assertRaisesRegex(RuntimeError, "not on whitelist") as caught:
            resolve_audio_inputs(AudioSettings(voice=playlist.name), self.root, self.ffprobe)
        self.assertNotIn("UNDECLARED_mock", str(caught.exception))

    def test_renamed_playlist_is_rejected_by_render_input_too(self):
        playlist = self.playlist()
        inputs, options = audio_arguments([{"role": "voice", "path": str(playlist)}], AudioSettings(), 2)
        with self.assertRaisesRegex(RuntimeError, "not on whitelist") as caught:
            run_tool([str(self.ffmpeg), "-v", "error", "-nostdin", "-n", "-f", "lavfi", "-i",
                      "color=s=160x284:r=30:d=2", *inputs, "-map", "0:v:0", *options,
                      "-t", "2", "-c:v", "libx264", str(self.root / "blocked.mp4")])
        self.assertNotIn("UNDECLARED_mock", str(caught.exception))

    def test_script_renderer_adds_audio_and_decodes_both_streams(self):
        voice = self.tone("MOCK_voice.wav", 440, 1)
        music = self.tone("MOCK_music.wav", 880, 2)
        source = self.root / "script.json"
        save_plan(create_plan("작은 습관", duration=20), source)
        original = source.read_bytes()
        config = self.root / "audio.json"
        config.write_text(json.dumps({"voice": voice.name, "background_music": music.name}), encoding="utf-8")
        with tempfile.TemporaryDirectory(dir=OUTPUT_ROOT) as output:
            report = render_script(source, str(self.ffmpeg), job_dir=Path(output)/"job",
                                   allow_color_fallback=True, audio_config=config)
            self.assertTrue(report["audio"])
            self.assertTrue(report["full_decode_passed"])
            self.assertEqual(report["audio_codec"], "aac")
            self.assertEqual(len(report["audio_inputs"]), 2)
            self.assertTrue(Path(report["output"]).is_file())
        self.assertEqual(source.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
