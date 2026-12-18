"""Immutable local Heami narration and PCM placement for the existing renderer.

No alignment is inferred: scene timestamps are the planner's allotted slots.
The injected synthesizer writes one WAV; validation never trusts its duration.
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from typing import Protocol
import wave

from app.editor.local_reel import PROJECT_ROOT, OUTPUT_ROOT
from app.planner.reel_plan import JOBS_ROOT, validate_plan, create_plan

RATE = 16000
ENGINE = "microsoft_system_speech_heami"
MANIFEST = "narration.manifest.json"
CONFIG = "narration.audio.json"
VOICE = "audio/narration/voice.wav"


class NarrationError(ValueError):
    def __init__(self, code, **details):
        self.code, self.details = code, details
        super().__init__(code + (": " + json.dumps(details, ensure_ascii=False) if details else ""))


class Synthesizer(Protocol):
    def synthesize(self, text: str, destination: Path) -> None: ...


class HeamiSynthesizer:
    """Windows System.Speech, fixed native 16kHz, rate zero; plain text only."""
    simulated = False

    def synthesize(self, text, destination):
        if os.name != "nt":
            raise NarrationError("NARRATION_HEAMI_UNAVAILABLE")
        script = r"""
$ErrorActionPreference='Stop'
[Console]::InputEncoding=New-Object System.Text.UTF8Encoding($false)
Add-Type -AssemblyName System.Speech
$r=[Console]::In.ReadToEnd() | ConvertFrom-Json
$s=New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
  $v=@($s.GetInstalledVoices() | Where-Object {$_.Enabled -and $_.VoiceInfo.Name -eq 'Microsoft Heami Desktop' -and $_.VoiceInfo.Culture.Name -eq 'ko-KR'})
  if ($v.Count -ne 1) {throw 'HEAMI_UNAVAILABLE'}
  $s.SelectVoice('Microsoft Heami Desktop'); $s.Rate=0
  $f=New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000,[System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,[System.Speech.AudioFormat.AudioChannel]::Mono)
  $s.SetOutputToWaveFile([string]$r.path,$f)
  $s.Speak([string]$r.text)
  $s.SetOutputToNull()
} finally {$s.Dispose()}
"""
        executable = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        try:
            result = subprocess.run([str(executable), "-NoProfile", "-NonInteractive", "-EncodedCommand",
                                     base64.b64encode(script.encode("utf-16-le")).decode("ascii")],
                                    input=json.dumps({"text": text, "path": str(destination)}, ensure_ascii=True).encode("utf-8"),
                                    capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise NarrationError("NARRATION_TTS_FAILED", error_type=type(error).__name__) from None
        if result.returncode:
            raise NarrationError("NARRATION_TTS_FAILED", exit_code=result.returncode)


def _safe(path, allowed, *, file=False):
    path, allowed = Path(path), Path(allowed).absolute()
    if (not path.is_absolute() or str(path).startswith(("\\\\", "//")) or ".." in path.parts
            or any(":" in p for p in path.parts[1:]) or not path.is_relative_to(allowed) or path == allowed):
        raise NarrationError("NARRATION_PATH_INVALID")
    if os.name == "nt":
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3:
            raise NarrationError("NARRATION_PATH_INVALID")
    for component in (*reversed(path.parents), path):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise NarrationError("NARRATION_PATH_INVALID")
        if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
            raise NarrationError("NARRATION_PATH_INVALID")
    if file and (not path.is_file() or not stat.S_ISREG(path.stat().st_mode)):
        raise NarrationError("NARRATION_FILE_MISSING")
    return path


def _child(root, relative):
    if not isinstance(relative, str) or not relative or "\\" in relative or ":" in relative or Path(relative).is_absolute():
        raise NarrationError("NARRATION_PATH_INVALID")
    return _safe(root / relative, root, file=True)


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _json(path):
    def pairs(items):
        result = {}
        for k, v in items:
            if k in result:
                raise NarrationError("NARRATION_MANIFEST_INVALID")
            result[k] = v
        return result
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (ValueError, UnicodeError) as error:
        raise NarrationError("NARRATION_MANIFEST_INVALID") from error


def _plan_hash(plan):
    if not isinstance(plan, dict):
        raise NarrationError("NARRATION_SOURCE_INVALID")
    try:
        validate_plan(plan)
    except (KeyError, TypeError, ValueError):
        raise NarrationError("NARRATION_SOURCE_INVALID") from None
    if any(type(s["id"]) is not int for s in plan["scenes"]):
        raise NarrationError("NARRATION_SCENES_INVALID")
    core = {"topic": plan["topic"], "duration_seconds": plan["duration_seconds"],
            "scenes": [{k: s[k] for k in ("id", "narration", "start_seconds", "end_seconds", "duration_seconds")}
                       for s in plan["scenes"]]}
    return hashlib.sha256(json.dumps(core, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def inspect_wav(path):
    """Count actual uncompressed frames, rejecting truncated/unsupported WAVs."""
    path = _safe(Path(path).absolute(), OUTPUT_ROOT, file=True)
    try:
        with wave.open(str(path), "rb") as stream:
            if (stream.getnchannels(), stream.getsampwidth(), stream.getframerate(), stream.getcomptype()) != (1, 2, RATE, "NONE"):
                raise NarrationError("NARRATION_WAV_FORMAT")
            count = stream.getnframes()
            pcm = stream.readframes(count + 1)
            if count <= 0 or len(pcm) != count * 2:
                raise NarrationError("NARRATION_WAV_TRUNCATED")
    except (wave.Error, EOFError) as error:
        raise NarrationError("NARRATION_WAV_FORMAT") from error
    return {"frame_count": count, "duration_ms": count * 1000 / RATE, "sha256": _sha(path), "pcm": pcm}


def _write_wav(path, pcm):
    _safe(path, OUTPUT_ROOT)
    with path.open("xb") as handle:
        with wave.open(handle, "wb") as stream:
            stream.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
            stream.writeframes(pcm)
        handle.flush()
        os.fsync(handle.fileno())


def _record(scene, relative, info):
    start, limit = scene["start_seconds"] * 1000, scene["end_seconds"] * 1000
    allowed = limit - start
    if info["frame_count"] > allowed * RATE // 1000:
        raise NarrationError("NARRATION_DURATION_EXCEEDS_SCENE", scene_id=scene["id"],
                             duration_ms=info["duration_ms"], allowed_ms=allowed,
                             excess_ms=info["duration_ms"] - allowed)
    return {"scene_id": scene["id"], "narration_file": relative, "frame_count": info["frame_count"],
            "duration_ms": info["duration_ms"], "sha256": info["sha256"], "start_ms": start,
            "end_ms": start + info["duration_ms"], "scene_end_ms": limit, "status": "validated"}


def validate_manifest(path, *, expected_plan=None):
    path = _safe(Path(path).absolute(), OUTPUT_ROOT, file=True)
    root = path.parent
    manifest = _json(path)
    fields = {"version", "engine", "sample_rate", "sample_width_bits", "channels", "simulated",
              "source_script", "source_sha256", "plan_sha256", "scenes", "voice"}
    if (not isinstance(manifest, dict) or set(manifest) != fields or type(manifest["version"]) is not int
            or manifest["version"] != 1 or manifest["engine"] != ENGINE or type(manifest["simulated"]) is not bool
            or any(type(manifest[k]) is not int or manifest[k] != v for k, v in
                   (("sample_rate", RATE), ("sample_width_bits", 16), ("channels", 1)))):
        raise NarrationError("NARRATION_MANIFEST_INVALID")
    source = _child(root, manifest["source_script"])
    if manifest["source_script"] != "source_script.json" or _sha(source) != manifest["source_sha256"]:
        raise NarrationError("NARRATION_SOURCE_CHANGED")
    plan = _json(source)
    try:
        plan_hash = _plan_hash(plan)
        if manifest["plan_sha256"] != plan_hash or (expected_plan is not None and _plan_hash(expected_plan) != plan_hash):
            raise NarrationError("NARRATION_PLAN_MISMATCH")
    except (KeyError, TypeError, ValueError) as error:
        if isinstance(error, NarrationError):
            raise
        raise NarrationError("NARRATION_PLAN_MISMATCH") from None
    rows = manifest["scenes"]
    if not isinstance(rows, list) or len(rows) != len(plan["scenes"]):
        raise NarrationError("NARRATION_SCENES_INVALID")
    pcm = bytearray(plan["duration_seconds"] * RATE * 2)
    for row, scene in zip(rows, plan["scenes"]):
        name = f"audio/narration/scene-{scene['id']:03}.wav"
        info = inspect_wav(_child(root, name))
        expected = _record(scene, name, info)
        if (not isinstance(row, dict) or row != expected
                or any(type(row.get(k)) is not int for k in ("scene_id", "frame_count", "start_ms", "scene_end_ms"))
                or any(type(row.get(k)) not in (int, float) for k in ("duration_ms", "end_ms"))):
            raise NarrationError("NARRATION_SCENES_INVALID")
        start = scene["start_seconds"] * RATE * 2
        pcm[start:start + len(info["pcm"])] = info["pcm"]
    voice = inspect_wav(_child(root, VOICE))
    if (not isinstance(manifest["voice"], dict)
            or manifest["voice"] != {"narration_file": VOICE, **{k: voice[k] for k in ("frame_count", "duration_ms", "sha256")}}
            or type(manifest["voice"].get("frame_count")) is not int
            or type(manifest["voice"].get("duration_ms")) not in (int, float) or voice["pcm"] != pcm):
        raise NarrationError("NARRATION_VOICE_INVALID")
    return manifest


def prepare_narration(script, output_dir, *, synthesizer=None):
    """Create a new immutable bundle, or verify and reuse a complete bundle.

    Partial bundles are retained for diagnosis and never regenerated in place.
    No private media is discovered; only the explicitly supplied jobs script is read.
    """
    script = _safe(Path(script).absolute(), JOBS_ROOT, file=True)
    if script.suffix.lower() != ".json":
        raise NarrationError("NARRATION_SOURCE_INVALID")
    root = _safe(Path(output_dir).absolute(), OUTPUT_ROOT)
    plan, raw = _json(script), script.read_bytes()
    _plan_hash(plan)
    result = {"manifest": str(root / MANIFEST), "audio_config": str(root / CONFIG), "voice": str(root / VOICE)}
    if root.exists():
        if not (root / MANIFEST).is_file():
            raise NarrationError("NARRATION_INCOMPLETE")
        manifest = validate_manifest(root / MANIFEST, expected_plan=plan)
        if manifest["source_sha256"] != hashlib.sha256(raw).hexdigest() or _json(_safe(root / CONFIG, root, file=True)) != {"voice": VOICE}:
            raise NarrationError("NARRATION_SOURCE_CHANGED")
        return result
    root.mkdir(parents=True, exist_ok=False)
    (root / "audio/narration").mkdir(parents=True)
    with (root / "source_script.json").open("xb") as stream:
        stream.write(raw)
    engine = synthesizer if synthesizer is not None else HeamiSynthesizer()
    rows = []
    pcm = bytearray(plan["duration_seconds"] * RATE * 2)
    for scene in plan["scenes"]:
        name = f"audio/narration/scene-{scene['id']:03}.wav"
        destination = _safe(root / name, root)
        if destination.exists():
            raise NarrationError("NARRATION_EXISTING_FILE")
        try:
            engine.synthesize(scene["narration"], destination)
        except Exception as error:
            raise NarrationError("NARRATION_TTS_FAILED", scene_id=scene["id"], error_type=type(error).__name__) from None
        info = inspect_wav(destination)
        rows.append(_record(scene, name, info))
        start = scene["start_seconds"] * RATE * 2
        pcm[start:start + len(info["pcm"])] = info["pcm"]
    _write_wav(root / VOICE, pcm)
    voice = inspect_wav(root / VOICE)
    manifest = {"version": 1, "engine": ENGINE, "sample_rate": RATE, "sample_width_bits": 16, "channels": 1,
                "simulated": bool(getattr(engine, "simulated", True)), "source_script": "source_script.json",
                "source_sha256": hashlib.sha256(raw).hexdigest(), "plan_sha256": _plan_hash(plan), "scenes": rows,
                "voice": {"narration_file": VOICE, **{k: voice[k] for k in ("frame_count", "duration_ms", "sha256")}}}
    from app.pipeline.state_store import publish_json
    publish_json(root / CONFIG, {"voice": VOICE})
    publish_json(root / MANIFEST, manifest)  # completion marker is published last
    validate_manifest(root / MANIFEST, expected_plan=plan)
    return result


def capture_narration(config, settings, base, *, expected=None, expected_plan=None):
    """Optional sidecar binding, outside the unchanged AudioSettings schema."""
    from app.editor.audio import _local_path
    voice = _local_path(settings.voice, base) if settings.voice else None
    marker = Path(config).name == CONFIG if config is not None else False
    marked_voice = voice is not None and voice.as_posix().endswith("/" + VOICE)
    if not marker and not marked_voice:
        if expected is not None:
            raise NarrationError("NARRATION_BINDING_CHANGED")
        return None
    if voice is None or not marked_voice:
        raise NarrationError("NARRATION_BINDING_CHANGED")
    declared_voice = Path(settings.voice)
    _safe(declared_voice if declared_voice.is_absolute() else base / declared_voice, OUTPUT_ROOT, file=True)
    if config is not None:
        _safe(Path(config).absolute(), PROJECT_ROOT, file=True)
    root = voice.parents[2]
    path = _safe(root / MANIFEST, OUTPUT_ROOT, file=True)
    binding = {"manifest_path": path.relative_to(PROJECT_ROOT).as_posix(), "manifest_sha256": _sha(path)}
    if expected is not None and expected != binding:
        raise NarrationError("NARRATION_BINDING_CHANGED")
    validate_manifest(path, expected_plan=expected_plan)
    return binding


def prepared_output_matches(output, config):
    """The only preexisting output allowed for a new run is its verified bundle."""
    try:
        _safe(Path(output), OUTPUT_ROOT)
        if {p.name for p in output.iterdir()} != {"narration"}:
            return False
        root = output / "narration"
        binding = config["audio"]["narration"]
        path = _safe(root / MANIFEST, OUTPUT_ROOT, file=True)
        if binding != {"manifest_path": path.relative_to(PROJECT_ROOT).as_posix(), "manifest_sha256": _sha(path)}:
            return False
        manifest = validate_manifest(path, expected_plan=create_plan(config["topic"], config["duration"]))
        voice_inputs = [r for r in config["audio"]["inputs"] if r["role"] == "voice"]
        if (len(voice_inputs) != 1 or voice_inputs[0]["path"] != (root / VOICE).relative_to(PROJECT_ROOT).as_posix()
                or voice_inputs[0]["sha256"] != manifest["voice"]["sha256"]
                or _json(root / CONFIG) != {"voice": VOICE}):
            return False
        files = {MANIFEST, CONFIG, "source_script.json", VOICE, *[r["narration_file"] for r in manifest["scenes"]]}
        for item in root.rglob("*"):
            _safe(item, OUTPUT_ROOT, file=item.is_file())
            if not item.is_file() and item.relative_to(root).as_posix() not in ("audio", "audio/narration"):
                return False
        return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()} == files
    except (OSError, ValueError, TypeError, KeyError):
        return False


def main():
    parser = argparse.ArgumentParser(description="Local Heami WAV preparation only; no external API")
    parser.add_argument("--script", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = prepare_narration(args.script, args.output_dir)
    except (OSError, ValueError) as error:
        print(json.dumps({"status": "failed", "code": getattr(error, "code", "NARRATION_ERROR"),
                          "details": getattr(error, "details", {})}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps({"status": "validated", "external_api_used": False, **result}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
