"""Versioned pipeline state, separate from Flow's job ledger."""

from datetime import datetime, timezone
import hashlib
import json

from app.identity.store import identifier


STAGES = ("plan", "requests", "images", "flow", "render", "verify")
STATUSES = {"pending", "running", "completed", "failed", "waiting", "blocked"}


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


def validate_config(config):
    required = {"run_id", "topic", "duration", "mode", "tools", "fake_scenario"}
    if not isinstance(config, dict) or not required.issubset(config) or set(config)-required-{"audio", "layout", "effects", "images"}:
        raise ValueError("PIPELINE_CONFIG_INVALID")
    identifier(config["run_id"])
    if (config["mode"] != "local-mock" or type(config["duration"]) is not int
            or not 20 <= config["duration"] <= 30 or not isinstance(config["topic"], str)
            or not 1 <= len(config["topic"].strip()) <= 40):
        raise ValueError("LOCAL_MOCK_CONFIG_REQUIRED")
    if config["fake_scenario"] not in {"normal", "delayed", "unknown", "needs_login", "generation_failed", "download_failed"}:
        raise ValueError("INVALID_FAKE_SCENARIO")
    tools = config["tools"]
    if not isinstance(tools, dict) or set(tools) != {"ffmpeg", "ffprobe"} or any(not isinstance(v, str) or not v for v in tools.values()):
        raise ValueError("PIPELINE_TOOLS_INVALID")
    if "audio" in config:
        from app.pipeline.audio_binding import validate_binding
        validate_binding(config["audio"])
    if "layout" in config:
        from app.editor.layout import validate_layout_binding
        validate_layout_binding(config["layout"])
    if 'effects' in config:
        from app.editor.scene_effects import validate_effects_binding
        validate_effects_binding(config['effects'])
    if 'images' in config:
        from app.image_generator.scene_images import validate_images_binding
        validate_images_binding(config['images'])


def initial_state(config):
    validate_config(config)
    return {**({"audio_validation": None} if "audio" in config or 'effects' in config else {}),
            "schema_version": 1, "config": config, "config_hash": digest(config),
            "mode": "local-mock", "status": "pending", "created_at": now(), "updated_at": now(),
            "error": None, "final_video": None,
            "steps": {name: {"status": "pending", "attempts": 0, "input_hash": None,
                             "outputs": [], "work": None, "started_at": None, "finished_at": None,
                             "error": None} for name in STAGES}}


class Blocked(ValueError):
    pass


class Waiting(RuntimeError):
    pass
