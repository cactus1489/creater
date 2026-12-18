"""Read-only audio snapshots, using the editor's existing validators."""

import math
from pathlib import Path
import re

from app.editor.audio import AudioSettings, _local_path, load_audio_settings, resolve_audio_inputs
from app.editor.local_reel import PROJECT_ROOT
from app.pipeline.models import Blocked


def validate_binding(binding):
    if not isinstance(binding, dict) or set(binding) not in ({"config_path", "config_sha256", "settings", "inputs"},
                                                          {"config_path", "config_sha256", "settings", "inputs", "narration"}):
        raise ValueError("PIPELINE_AUDIO_BINDING_INVALID")
    if "narration" in binding:
        row = binding["narration"]
        if (not isinstance(row, dict) or set(row) != {"manifest_path", "manifest_sha256"}
                or not isinstance(row["manifest_path"], str) or not isinstance(row["manifest_sha256"], str)
                or re.fullmatch(r"[a-f0-9]{64}", row["manifest_sha256"]) is None):
            raise ValueError("PIPELINE_AUDIO_BINDING_INVALID")
        _local_path(row["manifest_path"], PROJECT_ROOT)
    if not isinstance(binding["config_path"], str) or _local_path(binding["config_path"], PROJECT_ROOT).suffix.lower() != ".json":
        raise ValueError("PIPELINE_AUDIO_BINDING_INVALID")
    if not isinstance(binding["config_sha256"], str) or re.fullmatch(r"[a-f0-9]{64}", binding["config_sha256"]) is None:
        raise ValueError("PIPELINE_AUDIO_BINDING_INVALID")
    defaults = AudioSettings().mix_settings()
    if not isinstance(binding["settings"], dict) or set(binding["settings"]) != set(defaults):
        raise ValueError("PIPELINE_AUDIO_BINDING_INVALID")
    AudioSettings(**binding["settings"])
    if not isinstance(binding["inputs"], list):
        raise ValueError("PIPELINE_AUDIO_BINDING_INVALID")
    roles = []
    for row in binding["inputs"]:
        if (not isinstance(row, dict) or set(row) != {"role", "path", "sha256", "duration_seconds"}
                or row["role"] not in ("voice", "background_music") or not isinstance(row["path"], str)
                or not isinstance(row["sha256"], str) or re.fullmatch(r"[a-f0-9]{64}", row["sha256"]) is None
                or type(row["duration_seconds"]) not in (int, float) or not math.isfinite(row["duration_seconds"])
                or row["duration_seconds"] <= 0):
            raise ValueError("PIPELINE_AUDIO_BINDING_INVALID")
        _local_path(row["path"], PROJECT_ROOT)
        roles.append(row["role"])
    if roles not in ([], ["voice"], ["background_music"], ["voice", "background_music"]):
        raise ValueError("PIPELINE_AUDIO_BINDING_INVALID")


def capture_audio(config_path, ffprobe, *, expected=None):
    from app.pipeline.state_store import file_hash
    path = _local_path(str(config_path), Path.cwd())
    if path.suffix.lower() != ".json":
        raise ValueError("PIPELINE_AUDIO_CONFIG_REQUIRED")
    if expected is not None:
        validate_binding(expected)
        if path.relative_to(PROJECT_ROOT).as_posix() != expected["config_path"]:
            raise Blocked("PIPELINE_AUDIO_INPUT_CHANGED")
    config_hash = file_hash(path)
    if expected is not None and config_hash != expected["config_sha256"]:
        raise Blocked("PIPELINE_AUDIO_INPUT_CHANGED")
    settings, base = load_audio_settings(PROJECT_ROOT / "jobs/unused-script.json", path)
    from app.editor.narration import capture_narration
    narration = capture_narration(path, settings, base, expected=expected.get("narration") if expected else None)
    if expected is not None and narration != expected.get("narration"):
        raise Blocked("PIPELINE_AUDIO_INPUT_CHANGED")
    if expected is not None:
        selected = []
        for role in ("voice", "background_music"):
            declared = getattr(settings, role)
            if declared is not None:
                selected.append((role, _local_path(declared, base)))
        selected_paths = [(role, candidate.relative_to(PROJECT_ROOT).as_posix()) for role, candidate in selected]
        if settings.mix_settings() != expected["settings"] or selected_paths != [(r["role"], r["path"]) for r in expected["inputs"]]:
            raise Blocked("PIPELINE_AUDIO_INPUT_CHANGED")
        for (_, candidate), previous in zip(selected, expected["inputs"]):
            if file_hash(candidate) != previous["sha256"]:
                raise Blocked("PIPELINE_AUDIO_INPUT_CHANGED")
    records = resolve_audio_inputs(settings, base, Path(ffprobe))
    after, _ = load_audio_settings(PROJECT_ROOT / "jobs/unused-script.json", path)
    if file_hash(path) != config_hash or settings != after:
        raise Blocked("PIPELINE_AUDIO_INPUT_CHANGED")
    binding = {"config_path": path.relative_to(PROJECT_ROOT).as_posix(), "config_sha256": config_hash,
               "settings": settings.mix_settings(),
               "inputs": [{**row, "path": Path(row["path"]).relative_to(PROJECT_ROOT).as_posix()} for row in records]}
    if narration is not None:
        if capture_narration(path, after, base, expected=narration) != narration:
            raise Blocked("PIPELINE_AUDIO_INPUT_CHANGED")
        binding["narration"] = narration
    validate_binding(binding)
    return binding


def assert_current_audio(config):
    binding = config.get("audio")
    if binding is None:
        return
    try:
        validate_binding(binding)
        path = _local_path(binding["config_path"], PROJECT_ROOT)
        current = capture_audio(path, config["tools"]["ffprobe"], expected=binding)
        if current != binding:
            raise ValueError()
        if "narration" in binding:
            from app.editor.narration import validate_manifest
            from app.planner.reel_plan import create_plan
            validate_manifest(PROJECT_ROOT / binding["narration"]["manifest_path"],
                              expected_plan=create_plan(config["topic"], config["duration"]))
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        raise Blocked("PIPELINE_AUDIO_INPUT_CHANGED") from None


def config_path(config):
    binding = config.get("audio")
    return _local_path(binding["config_path"], PROJECT_ROOT) if binding else None


def audio_summary(config):
    binding = config.get("audio")
    if not binding:
        return {"audio": False}
    return {"audio": bool(binding["inputs"]), "audio_inputs": binding["inputs"],
            "audio_settings": binding["settings"], "audio_config": binding["config_path"],
            "audio_config_sha256": binding["config_sha256"], "audio_input_origin": "explicit_local_unclassified",
            **({"narration": binding["narration"]} if "narration" in binding else {})}
