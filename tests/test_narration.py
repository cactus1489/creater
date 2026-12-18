"""Local synthetic PCM tests; real Heami/FFmpeg are explicitly opt-in."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
import wave
from unittest.mock import patch

from app.editor import narration as n
from app.editor.audio import load_audio_settings
from app.editor.local_reel import OUTPUT_ROOT
from app.planner.reel_plan import JOBS_ROOT, create_plan


class FakeTTS:
    simulated = True

    def __init__(self, frames=16001, rate=16000, fail=False):
        self.frames, self.rate, self.fail = frames, rate, fail
        self.calls = []

    def synthesize(self, text, destination):
        self.calls.append(text)
        if self.fail:
            raise RuntimeError("TEST_TTS_FAILED")
        with wave.open(str(destination), "wb") as w:
            w.setparams((1, 2, self.rate, 0, "NONE", "not compressed"))
            w.writeframes(len(self.calls).to_bytes(2, "little") * self.frames)


class NarrationTests(unittest.TestCase):
    def setUp(self):
        j = tempfile.TemporaryDirectory(dir=JOBS_ROOT)
        o = tempfile.TemporaryDirectory(dir=OUTPUT_ROOT)
        self.addCleanup(j.cleanup)
        self.addCleanup(o.cleanup)
        self.jobs, self.output = Path(j.name), Path(o.name)
        self.plan = create_plan("아침 챙겨 먹기", 24)
        self.script = self.jobs / "script.json"
        self.script.write_text(json.dumps(self.plan, ensure_ascii=False), encoding="utf-8")
        self.root = self.output / "narration"
        self.tts = FakeTTS()

    def prepare(self):
        return n.prepare_narration(self.script, self.root, synthesizer=self.tts)

    def snapshot(self):
        return {p.relative_to(self.root).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns)
                for p in self.root.rglob("*") if p.is_file()}

    def change_manifest(self, change):
        path = self.root / "narration.manifest.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        change(data)
        path.write_text(json.dumps(data), encoding="utf-8")

    def test_generate_five_valid_wavs_and_hashes(self):
        result = self.prepare()
        manifest = n.validate_manifest(Path(result["manifest"]))
        self.assertEqual(len(self.tts.calls), 5)
        self.assertEqual([r["scene_id"] for r in manifest["scenes"]], [1, 2, 3, 4, 5])
        for row in manifest["scenes"]:
            self.assertEqual(row["duration_ms"], 1000.0625)
            self.assertEqual(row["sha256"], hashlib.sha256((self.root / row["narration_file"]).read_bytes()).hexdigest())
        self.assertEqual(manifest["voice"]["duration_ms"], 24000)

    def test_padding_preserves_pcm_and_scene_positions(self):
        manifest = n.validate_manifest(Path(self.prepare()["manifest"]))
        with wave.open(str(self.root / manifest["voice"]["narration_file"]), "rb") as w:
            pcm = w.readframes(w.getnframes())
        for row in manifest["scenes"]:
            start, end = int(row["start_ms"] * 16), int(row["scene_end_ms"] * 16)
            actual = row["frame_count"]
            self.assertEqual(pcm[start*2:(start+actual)*2], row["scene_id"].to_bytes(2, "little") * actual)
            self.assertEqual(pcm[(start+actual)*2:end*2], b"\0" * (end-start-actual)*2)

    def test_repeat_never_calls_tts_or_changes_files(self):
        first = self.prepare()
        before = self.snapshot()
        with patch.object(self.tts, "synthesize", side_effect=AssertionError("NO_REGENERATION")):
            self.assertEqual(first, self.prepare())
        self.assertEqual(before, self.snapshot())

    def test_overflow_one_frame_is_error_not_trimmed(self):
        self.tts.frames = 48001
        with self.assertRaises(n.NarrationError) as error:
            self.prepare()
        self.assertEqual(error.exception.code, "NARRATION_DURATION_EXCEEDS_SCENE")
        self.assertEqual(error.exception.details, {"scene_id": 1, "duration_ms": 3000.0625,
                         "allowed_ms": 3000, "excess_ms": 0.0625})
        self.assertFalse((self.root / "narration.manifest.json").exists())
        self.assertEqual(n.inspect_wav(self.root / "audio/narration/scene-001.wav")["frame_count"], 48001)

    def test_exact_scene_limit_allowed(self):
        self.tts.frames = 48000
        self.assertEqual(n.validate_manifest(Path(self.prepare()["manifest"]))["scenes"][0]["duration_ms"], 3000)

    def test_sample_rate_mismatch(self):
        self.tts.rate = 24000
        with self.assertRaisesRegex(n.NarrationError, "NARRATION_WAV_FORMAT"):
            self.prepare()

    def test_bad_and_truncated_wav(self):
        path = self.output / "bad.wav"
        for content in (b"not wav", b"RIFF\0\0\0\0WAVE"):
            path.write_bytes(content)
            with self.assertRaises(n.NarrationError):
                n.inspect_wav(path)
        self.tts.synthesize("fixture", path)
        path.write_bytes(path.read_bytes()[:-2])
        with self.assertRaises(n.NarrationError):
            n.inspect_wav(path)

    def test_tts_failure_keeps_partial_directory_without_manifest(self):
        self.tts.fail = True
        with self.assertRaisesRegex(n.NarrationError, "NARRATION_TTS_FAILED"):
            self.prepare()
        self.assertTrue(self.root.is_dir())
        self.assertFalse((self.root / "narration.manifest.json").exists())
        with self.assertRaisesRegex(n.NarrationError, "NARRATION_INCOMPLETE"):
            self.prepare()

    def test_missing_scene_rejected(self):
        self.prepare()
        self.change_manifest(lambda m: m["scenes"].pop())
        with self.assertRaises(n.NarrationError):
            n.validate_manifest(self.root / "narration.manifest.json")

    def test_duplicate_scene_rejected(self):
        self.prepare()
        self.change_manifest(lambda m: m["scenes"][1].update(scene_id=1))
        with self.assertRaises(n.NarrationError):
            n.validate_manifest(self.root / "narration.manifest.json")

    def test_manifest_path_escape_rejected(self):
        self.prepare()
        self.change_manifest(lambda m: m["scenes"][0].update(narration_file="../outside.wav"))
        with self.assertRaises(n.NarrationError):
            n.validate_manifest(self.root / "narration.manifest.json")

    def test_output_outside_allowed_root_rejected(self):
        with self.assertRaises(n.NarrationError):
            n.prepare_narration(self.script, self.jobs / "outside", synthesizer=self.tts)
        self.assertEqual(self.tts.calls, [])

    def test_source_symlink_rejected(self):
        link = self.jobs / "linked.json"
        try:
            link.symlink_to(self.script)
        except OSError:
            self.skipTest("OS does not permit symlink creation")
        with self.assertRaises(n.NarrationError):
            n.prepare_narration(link, self.root, synthesizer=self.tts)

    def test_hardlink_rejected(self):
        self.prepare()
        os.link(self.root / "audio/narration/scene-001.wav", self.output / "hard.wav")
        with self.assertRaises(n.NarrationError):
            n.validate_manifest(self.root / "narration.manifest.json")

    def test_hash_mismatch(self):
        self.prepare()
        path = self.root / "audio/narration/scene-001.wav"
        data = path.read_bytes()
        path.write_bytes(data[:-2] + b"\0\0")
        with self.assertRaises(n.NarrationError):
            n.validate_manifest(self.root / "narration.manifest.json")

    def test_pcm_manifest_length_and_timing_tampering(self):
        self.prepare()
        path = self.root / "narration.manifest.json"
        original = path.read_bytes()
        for values in ({"duration_ms": 1000}, {"start_ms": 1}, {"scene_end_ms": 99999}, {"frame_count": True}):
            path.write_bytes(original)
            self.change_manifest(lambda m: m["scenes"][0].update(values))
            with self.assertRaises(n.NarrationError):
                n.validate_manifest(path)

    def test_changed_script_rejects_reuse(self):
        self.prepare()
        self.script.write_text(json.dumps(create_plan("퇴근 후 산책", 24)), encoding="utf-8")
        with self.assertRaises(n.NarrationError):
            self.prepare()

    def test_expected_plan_must_match_narration(self):
        path = Path(self.prepare()["manifest"])
        with self.assertRaises(n.NarrationError):
            n.validate_manifest(path, expected_plan=create_plan("물 마시기", 24))

    def test_voice_config_uses_existing_contract(self):
        result = self.prepare()
        settings, base = load_audio_settings(self.script, Path(result["audio_config"]))
        self.assertEqual((base / settings.voice).resolve(), Path(result["voice"]))
        self.assertEqual(set(json.loads(Path(result["audio_config"]).read_text())), {"voice"})
        config = self.jobs / "unknown.json"
        config.write_text('{"narration_manifest":"forbidden"}')
        with self.assertRaises(ValueError):
            load_audio_settings(self.script, config)

    def test_audio_binding_pins_manifest_and_rejects_removal(self):
        from app.pipeline.audio_binding import capture_audio
        result = self.prepare()
        probe = json.dumps({"streams": [{"codec_type": "audio", "duration": "24"}]})
        with patch("app.editor.audio.run_tool", return_value=probe):
            binding = capture_audio(result["audio_config"], "ffprobe")
            self.assertEqual(binding["narration"]["manifest_sha256"], hashlib.sha256(Path(result["manifest"]).read_bytes()).hexdigest())
            Path(result["manifest"]).unlink()
            with self.assertRaises(ValueError):
                capture_audio(result["audio_config"], "ffprobe", expected=binding)

    def test_prepared_output_guard_is_narrow(self):
        from app.pipeline.audio_binding import capture_audio
        result = self.prepare()
        with patch("app.editor.audio.run_tool", return_value=json.dumps({"streams": [{"codec_type": "audio", "duration": "24"}]})):
            config = {"topic": self.plan["topic"], "duration": 24, "audio": capture_audio(result["audio_config"], "ffprobe")}
        self.assertTrue(n.prepared_output_matches(self.output, config))
        (self.output / "old.mp4").write_bytes(b"existing")
        self.assertFalse(n.prepared_output_matches(self.output, config))

    def test_manifest_change_rejected_before_probe(self):
        from app.pipeline.audio_binding import capture_audio
        result = self.prepare()
        with patch("app.editor.audio.run_tool", return_value=json.dumps({"streams": [{"codec_type": "audio", "duration": "24"}]})):
            binding = capture_audio(result["audio_config"], "ffprobe")
        self.change_manifest(lambda m: m.update(simulated=False))
        with patch("app.pipeline.audio_binding.resolve_audio_inputs", side_effect=AssertionError("NO_PROBE")):
            with self.assertRaises(ValueError):
                capture_audio(result["audio_config"], "ffprobe", expected=binding)

    def test_voice_pcm_padding_tampering_rejected(self):
        result = self.prepare()
        path = Path(result["voice"])
        data = path.read_bytes()
        path.write_bytes(data[:-2] + b"\1\0")
        self.change_manifest(lambda m: m["voice"].update(sha256=hashlib.sha256(path.read_bytes()).hexdigest()))
        with self.assertRaisesRegex(n.NarrationError, "NARRATION_VOICE_INVALID"):
            n.validate_manifest(Path(result["manifest"]))

    def test_incomplete_bundle_is_never_repaired_or_overwritten(self):
        self.tts.fail = True
        with self.assertRaises(n.NarrationError):
            self.prepare()
        before = self.snapshot()
        self.tts.fail = False
        with self.assertRaises(n.NarrationError):
            self.prepare()
        self.assertEqual(before, self.snapshot())

    def test_prepared_output_with_wrong_topic_rejected(self):
        from app.pipeline.audio_binding import capture_audio
        result = self.prepare()
        with patch("app.editor.audio.run_tool", return_value=json.dumps({"streams": [{"codec_type": "audio", "duration": "24"}]})):
            config = {"topic": "물 마시기", "duration": 24, "audio": capture_audio(result["audio_config"], "ffprobe")}
        self.assertFalse(n.prepared_output_matches(self.output, config))

    def test_existing_bgm_configuration_can_use_verified_voice(self):
        from app.pipeline.audio_binding import capture_audio
        result = self.prepare()
        self.tts.synthesize("synthetic background tone", self.jobs / "MOCK_music.wav")
        mixed = self.jobs / "mixed.json"
        mixed.write_text(json.dumps({"voice": result["voice"], "background_music": "MOCK_music.wav"}), encoding="utf-8")
        with patch("app.editor.audio.run_tool", return_value=json.dumps({"streams": [{"codec_type": "audio", "duration": "24"}]})):
            config = {"topic": self.plan["topic"], "duration": 24, "audio": capture_audio(mixed, "ffprobe")}
        self.assertEqual(len(config["audio"]["inputs"]), 2)
        self.assertTrue(n.prepared_output_matches(self.output, config))

    def test_channel_width_and_empty_wav_rejected(self):
        path = self.output / "bad.wav"
        for channels, width, pcm in ((2, 2, b"\0"*64), (1, 1, b"\0"*64), (1, 2, b"")):
            with wave.open(str(path), "wb") as w:
                w.setparams((channels, width, 16000, 0, "NONE", "not compressed"))
                w.writeframes(pcm)
            with self.assertRaises(n.NarrationError):
                n.inspect_wav(path)

    def test_duplicate_input_scene_rejected_before_tts(self):
        self.plan["scenes"][1]["id"] = 1
        self.script.write_text(json.dumps(self.plan), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertFalse(self.root.exists())
        self.assertEqual(self.tts.calls, [])

    def test_missing_input_scene_and_non_object_script(self):
        for plan in ([], {**self.plan, "scenes": self.plan["scenes"][:-1]}):
            self.script.write_text(json.dumps(plan), encoding="utf-8")
            with self.assertRaises(n.NarrationError):
                self.prepare()
        self.assertEqual(self.tts.calls, [])

    def test_manifest_unknown_fields_and_duplicate_json_keys_rejected(self):
        path = Path(self.prepare()["manifest"])
        original = path.read_bytes()
        self.change_manifest(lambda m: m.update(unknown=True))
        with self.assertRaises(n.NarrationError):
            n.validate_manifest(path)
        path.write_bytes(original.replace(b'"version": 1', b'"version": 1, "version": 1'))
        with self.assertRaises(n.NarrationError):
            n.validate_manifest(path)

    def test_network_and_parent_output_paths_rejected(self):
        for path in (Path(r"\\server\share\narration"), self.output / ".." / "escaped"):
            with self.assertRaises(n.NarrationError):
                n.prepare_narration(self.script, path, synthesizer=self.tts)
        self.assertEqual(self.tts.calls, [])

    def test_reparse_output_rejected_without_requiring_admin(self):
        from types import SimpleNamespace
        original = Path.lstat
        self.root.mkdir()
        def reparse(path, *args, **kwargs):
            result = original(path, *args, **kwargs)
            if path == self.root:
                return SimpleNamespace(st_mode=result.st_mode, st_file_attributes=0x400)
            return result
        with patch.object(Path, "lstat", reparse):
            with self.assertRaises(n.NarrationError):
                self.prepare()
        self.assertEqual(self.tts.calls, [])

    def test_manifest_tampering_blocks_pipeline_resume_before_stage(self):
        from app.pipeline.audio_binding import assert_current_audio, capture_audio
        result = self.prepare()
        with patch("app.editor.audio.run_tool", return_value=json.dumps({"streams": [{"codec_type": "audio", "duration": "24"}]})):
            config = {"topic": self.plan["topic"], "duration": 24, "tools": {"ffprobe": "ffprobe"},
                      "audio": capture_audio(result["audio_config"], "ffprobe")}
        self.change_manifest(lambda m: m.update(simulated=False))
        with self.assertRaisesRegex(ValueError, "PIPELINE_AUDIO_INPUT_CHANGED"):
            assert_current_audio(config)

    def test_renderer_rejects_changed_plan_before_creating_output(self):
        from app.editor.script_reel import render_script
        result = self.prepare()
        self.script.write_text(json.dumps(create_plan("물 마시기", 24)), encoding="utf-8")
        destination = self.output / "render"
        with patch("app.editor.script_reel.resolve_tool", return_value=self.script), patch("app.editor.script_reel.DEFAULT_FONT", self.script):
            with self.assertRaisesRegex(n.NarrationError, "NARRATION_PLAN_MISMATCH"):
                render_script(self.script, "ffmpeg", font=self.script, job_dir=destination,
                              audio_config=Path(result["audio_config"]))
        self.assertFalse(destination.exists())


@unittest.skipUnless(os.name == "nt" and os.environ.get("SUNNY_TEST_HEAMI") == "1", "Set SUNNY_TEST_HEAMI=1 on Windows")
class RealHeamiTests(unittest.TestCase):
    setUp = NarrationTests.setUp

    def test_real_heami(self):
        result = n.prepare_narration(self.script, self.root)
        manifest = n.validate_manifest(Path(result["manifest"]))
        self.assertFalse(manifest["simulated"])
        self.assertEqual(len(manifest["scenes"]), 5)

    @unittest.skipUnless(os.environ.get("SUNNY_TEST_FFMPEG"), "Set SUNNY_TEST_FFMPEG")
    def test_real_heami_existing_pipeline_and_immutable_resume(self):
        from app.pipeline import state_store
        from app.pipeline.runner import run, resume
        from app.editor.local_reel import run_tool
        from app.editor.script_reel import validate_render_probe
        result = n.prepare_narration(self.script, self.root)
        # Test-only roots isolate the shared Fake ledger from all existing jobs.
        with patch.object(state_store, "RUNS_ROOT", self.jobs / "runs"), patch.object(state_store, "RENDERS_ROOT", self.output.parent):
            run_id = self.output.name
            args = {"run_id": run_id, "topic": self.plan["topic"], "duration": 24,
                    "ffmpeg": os.environ["SUNNY_TEST_FFMPEG"], "audio_config": Path(result["audio_config"])}
            for target in ("socket.socket", "socket.create_connection", "socket.getaddrinfo", "urllib.request.urlopen"):
                self.addCleanup(patch.stopall)
                patch(target, side_effect=AssertionError("NETWORK_FORBIDDEN")).start()
            report = run(**args)
            self.assertEqual(report["status"], "completed", report)
            store = state_store.PipelineStore(run_id)
            paths = [*self.root.rglob("*"), store.path, *store.root.glob("receipts/*.json"), Path(report["final_video"])]
            before = {p: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns) for p in paths if p.is_file()}
            self.assertEqual(run(**args)["status"], "completed")
            self.assertEqual(resume(run_id)["status"], "completed")
            self.assertEqual(before, {p: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns) for p in before})
            probe = Path(os.environ["SUNNY_TEST_FFMPEG"]).with_name("ffprobe.exe")
            data = json.loads(run_tool([str(probe), "-v", "error", "-show_streams", "-show_format", "-of", "json", report["final_video"]]))
            self.assertEqual(validate_render_probe(data, 24, expect_audio=True)["audio_codec"], "aac")
            run_tool([os.environ["SUNNY_TEST_FFMPEG"], "-v", "error", "-xerror", "-nostdin", "-i", report["final_video"],
                      "-map", "0:v:0", "-map", "0:a:0", "-f", "null", "-"])


if __name__ == "__main__":
    unittest.main()
