"""Pipeline audio fingerprints and resume; only temporary synthetic WAV data."""

import hashlib
import json
import os
from pathlib import Path
import struct
import sys
import unittest
import wave
from unittest.mock import patch

import test_reel_pipeline as fixtures
from app.pipeline import stages, state_store
from app.pipeline.runner import run, resume, status
from app.pipeline.state_store import PipelineStore


class PipelineAudioTests(unittest.TestCase):
    setUp = fixtures.PipelineTests.setUp
    tearDown = fixtures.PipelineTests.tearDown
    start = fixtures.PipelineTests.start

    def fixture(self):
        root = state_store.RUNS_ROOT / "audio_fixtures"
        root.mkdir(exist_ok=True)
        voice = root / "MOCK_signal.wav"
        with wave.open(str(voice), "wb") as stream:
            stream.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            stream.writeframes(struct.pack("<h", 1000) * 48000)
        config = root / "audio.json"
        config.write_text(json.dumps({"voice": voice.name}), encoding="utf-8")
        self.stack.enter_context(patch("app.editor.audio.run_tool", return_value=json.dumps({
            "streams": [{"codec_type": "audio", "duration": "1"}], "format": {"duration": "1"}})))
        stages.verify_video.side_effect = lambda path, config: {"audio": bool(config.get("audio", {}).get("inputs")),
            "audio_codec": "aac", "audio_duration_seconds": 20.0, "duration_seconds": 20.0, "full_decode_passed": True}
        return config, voice

    def test_binding_passed_to_renderer_and_recorded_in_state_and_result(self):
        config, voice = self.fixture()
        result = self.start(audio_config=config)
        self.assertEqual(result["status"], "completed")
        self.assertTrue(result["audio"])
        self.assertEqual(stages.render_script.call_args.kwargs["audio_config"], config.resolve())
        state = PipelineStore("sample").read()
        self.assertEqual(state["config"]["audio"]["inputs"][0]["sha256"], hashlib.sha256(voice.read_bytes()).hexdigest())
        self.assertEqual(state["audio_validation"]["audio_codec"], "aac")
        report = json.loads((PipelineStore("sample").root / "result.json").read_text(encoding="utf-8"))
        self.assertTrue(report["audio"])
        self.assertEqual(report["audio_inputs"], state["config"]["audio"]["inputs"])

    def test_same_audio_run_and_resume_do_not_mix_again(self):
        config, _ = self.fixture()
        self.start(audio_config=config)
        before = PipelineStore("sample").path.read_bytes()
        with patch("app.pipeline.stages.execute", side_effect=AssertionError("NO_REMIX")):
            self.assertEqual(self.start(audio_config=config)["status"], "completed")
            self.assertEqual(resume("sample")["status"], "completed")
        self.assertEqual(len(self.renders), 1)
        self.assertEqual(PipelineStore("sample").path.read_bytes(), before)

    def test_changed_config_rejects_run_and_blocks_resume_without_overwrite(self):
        config, voice = self.fixture()
        result = self.start(audio_config=config)
        self.assertEqual(result["status"], "completed", result)
        video = Path(result["final_video"])
        before = video.read_bytes()
        config.write_text(json.dumps({"voice": voice.name, "voice_volume": 0.5}), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.start(audio_config=config)
        self.assertEqual(resume("sample")["status"], "blocked")
        self.assertEqual(video.read_bytes(), before)
        self.assertEqual(len(self.renders), 1)

    def test_changed_or_corrupt_audio_blocks_resume_before_mixing(self):
        config, voice = self.fixture()
        result = self.start(audio_config=config)
        original_video = Path(result["final_video"]).read_bytes()
        voice.write_bytes(b"corrupt signal")
        self.assertEqual(resume("sample")["status"], "blocked")
        self.assertEqual(Path(result["final_video"]).read_bytes(), original_video)
        self.assertEqual(len(self.renders), 1)

    def test_changed_config_is_blocked_before_probing_new_inputs(self):
        config, _ = self.fixture()
        self.start(audio_config=config)
        config.write_text('{"voice":"UNSELECTED.wav"}', encoding="utf-8")
        with patch("app.pipeline.audio_binding.resolve_audio_inputs", side_effect=AssertionError("NO_NEW_INPUT_READ")):
            with self.assertRaises(ValueError):
                self.start(audio_config=config)
            self.assertEqual(resume("sample")["status"], "blocked")

    def test_audio_checkpoint_loss_recovers_existing_mix(self):
        config, _ = self.fixture()
        save = PipelineStore.save
        failed = []
        def fail_once(store, document):
            if document["steps"]["render"]["status"] == "completed" and not failed:
                failed.append(True)
                raise OSError("checkpoint lost")
            return save(store, document)
        with patch.object(PipelineStore, "save", new=fail_once):
            self.assertEqual(self.start(audio_config=config)["status"], "failed")
        recovered = resume("sample")
        self.assertEqual(recovered["status"], "completed")
        self.assertTrue(recovered["audio_validation"]["audio"])
        self.assertEqual(len(self.renders), 1)

    def test_audio_changed_during_render_cannot_be_adopted_after_restore(self):
        config, voice = self.fixture()
        original = voice.read_bytes()
        render = stages.render_script.side_effect
        def change_after_mix(*args, **kwargs):
            result = render(*args, **kwargs)
            voice.write_bytes(b"changed during mix")
            return result
        stages.render_script.side_effect = change_after_mix
        self.assertEqual(self.start(audio_config=config)["status"], "blocked")
        voice.write_bytes(original)
        self.assertEqual(resume("sample")["status"], "blocked")
        self.assertEqual(len(self.renders), 1)

    def test_url_audio_and_bad_config_are_rejected_before_job_creation(self):
        config, _ = self.fixture()
        for raw in ('{"voice":"https://example.com/voice.wav"}', "{broken"):
            config.write_text(raw, encoding="utf-8")
            with self.assertRaises((ValueError, RuntimeError)):
                self.start(audio_config=config)
            self.assertFalse(PipelineStore("sample").root.exists())

    def test_rejection_marker_write_failure_cannot_make_changed_mix_reusable(self):
        config, voice = self.fixture()
        original = voice.read_bytes()
        render = stages.render_script.side_effect
        publish = stages.publish_json
        def changed_mix(*args, **kwargs):
            result = render(*args, **kwargs)
            voice.write_bytes(b"changed during mixing")
            return result
        def failed_marker(path, document):
            if "audio_rejected" in path.parts:
                raise OSError("marker disk write failed")
            return publish(path, document)
        stages.render_script.side_effect = changed_mix
        with patch("app.pipeline.stages.publish_json", side_effect=failed_marker):
            self.assertEqual(self.start(audio_config=config)["status"], "failed")
        voice.write_bytes(original)
        self.assertEqual(resume("sample")["status"], "blocked")
        self.assertEqual(len(self.renders), 1)

    def test_no_audio_retains_legacy_config_shape(self):
        result = self.start()
        self.assertFalse(result["audio"])
        state = PipelineStore("sample").read()
        self.assertNotIn("audio", state["config"])
        self.assertNotIn("audio_validation", state)
        before = PipelineStore("sample").path.read_bytes()
        self.assertEqual(resume("sample")["status"], "completed")
        self.assertEqual(PipelineStore("sample").path.read_bytes(), before)

    def atomic_fixture(self):
        from app.pipeline.models import initial_state
        store = PipelineStore("atomic")
        store.root.mkdir()
        config = {"run_id": "atomic", "topic": "습관", "duration": 20, "mode": "local-mock",
                  "tools": {"ffmpeg": sys.executable, "ffprobe": sys.executable}, "fake_scenario": "normal"}
        state = initial_state(config)
        store.save(state)
        before = store.path.read_bytes()
        state["status"] = "running"
        return store, state, before

    def test_transient_windows_state_replace_denial_retries_atomically(self):
        store, state, before = self.atomic_fixture()
        replace = os.replace
        calls = []
        def locked_once(source, destination):
            calls.append(source)
            if len(calls) == 1:
                self.assertEqual(store.path.read_bytes(), before)
                error = PermissionError("simulated Windows state file denial")
                error.winerror = 5
                raise error
            return replace(source, destination)
        with patch("app.flow.state_store.os.replace", side_effect=locked_once), patch("time.sleep"):
            store.save(state)
        self.assertEqual(store.read()["status"], "running")
        self.assertEqual(len(calls), 2)
        self.assertEqual(list(store.root.glob(".flow-*.tmp")), [])

    def test_persistent_windows_state_denial_is_bounded_and_preserves_old_state(self):
        store, state, before = self.atomic_fixture()
        error = PermissionError("persistent Windows state file denial")
        error.winerror = 32
        with patch("app.flow.state_store.os.replace", side_effect=error) as replace, patch("time.sleep") as sleep:
            with self.assertRaises(PermissionError):
                store.save(state)
        self.assertEqual(replace.call_count, 4)
        self.assertEqual(sleep.call_count, 3)
        self.assertEqual(store.path.read_bytes(), before)
        self.assertEqual(list(store.root.glob(".flow-*.tmp")), [])

    def test_flow_ledger_callback_is_not_repeated_after_windows_replace_denial(self):
        from app.flow.state_store import JSONLedger
        store = PipelineStore("ledger")
        store.root.mkdir()
        ledger = JSONLedger(store.root / "ledger.json", {"schema_version": 1, "counter": 0})
        replace = os.replace
        replacements, callbacks = [], []
        def locked_once(source, destination):
            replacements.append(source)
            if len(replacements) == 1:
                error = PermissionError("temporary ledger denial")
                error.winerror = 5
                raise error
            return replace(source, destination)
        def increment(document):
            callbacks.append(True)
            document["counter"] += 1
            return document["counter"]
        with patch("app.flow.state_store.os.replace", side_effect=locked_once), patch("time.sleep"):
            self.assertEqual(ledger.update(increment), 1)
        self.assertEqual(len(callbacks), 1)
        self.assertEqual(ledger.read()["counter"], 1)
        self.assertEqual(len(replacements), 2)


if __name__ == "__main__":
    unittest.main()
