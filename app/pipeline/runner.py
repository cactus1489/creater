"""Bounded run/resume orchestration with immutable per-stage completion receipts."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re

from app.editor.local_reel import DEFAULT_FONT, resolve_tool
from app.pipeline.models import STAGES, Blocked, Waiting, digest, initial_state, now, validate_config
from app.pipeline.state_store import PipelineStore, publish_json
from app.pipeline import stages
from app.pipeline.audio_binding import capture_audio, assert_current_audio, audio_summary
from app.editor.layout import capture_layout, assert_current_layout
from app.editor.scene_effects import capture_effects, assert_current_effects
from app.image_generator.scene_images import capture_images, assert_current_images


@dataclass
class Context:
    store: PipelineStore
    state: dict
    allow_policy_retry: bool = False

    @property
    def config(self):
        return self.state["config"]

    def checkpoint(self):
        self.state["updated_at"] = now()
        self.store.save(self.state)


def _summary(store, state):
    final_video = store.artifact_path(state["final_video"]) if state["final_video"] else None
    return {"run_id": store.run_id, "mode": "local-mock", "status": state["status"],
            "final_video": str(final_video) if final_video else None,
            "final_video_exists": final_video.is_file() if final_video else False,
            "state_file": str(store.path), "flow_ledger": str(store.flow_store.path),
            "external_api_used": False,
            "personal_material_used": None if (state["config"].get("audio", {}).get("inputs") or state['config'].get('effects',{}).get('inputs')
                or any(row['image_source']=='local_image' for row in state['config'].get('images',{}).get('inputs',[]))) else False,
            **audio_summary(state["config"]), "audio_validation": state.get("audio_validation"), "error": state["error"],
            **({'effects': state['config']['effects'], 'audio': bool(state['config'].get('audio',{}).get('inputs') or state['config']['effects']['inputs'])} if 'effects' in state['config'] else {}),
            "steps": {name: {key: row[key] for key in ("status", "attempts", "error")}
                      for name, row in state["steps"].items()}}


def _drive(store, state, *, allow_policy_retry=False):
    context = Context(store, state, allow_policy_retry)
    try:
        assert_current_audio(context.config)
        assert_current_layout(context.config)
        assert_current_effects(context.config)
        assert_current_images(context.config)
    except Blocked as error:
        state.update(status="blocked", error={"stage": "render", "code": str(error)}, final_video=None)
        context.checkpoint()
        return _summary(store, state)
    previous = []
    for name in STAGES:
        row = state["steps"][name]
        expected = digest({"stage_version": 1, "stage": name, "config_hash": state["config_hash"],
                           "previous_outputs": previous})
        try:
            if row["input_hash"] not in (None, expected):
                raise Blocked("PIPELINE_STAGE_INPUT_CHANGED")
            if row["status"] == "completed" or row["outputs"]:
                if row["input_hash"] != expected or not row["outputs"]:
                    raise Blocked("PIPELINE_COMPLETED_OUTPUT_MISSING")
                sealed = store.receipt(name, expected)
                if sealed is None or sealed != row["outputs"]:
                    raise Blocked("PIPELINE_RECEIPT_CHANGED")
                if row["status"] != "completed":
                    row.update(status="completed", error=None)
                    context.checkpoint()
            else:
                outputs = store.receipt(name, expected)
                if outputs is None:
                    row.update(status="running", input_hash=expected, started_at=now(), error=None)
                    row["attempts"] += 1
                    state.update(status="running", error=None)
                    context.checkpoint()
                    outputs = store.capture(stages.execute(name, context))
                    publish_json(store.receipt_path(name), {"stage": name, "input_hash": expected, "outputs": outputs})
                row.update(status="completed", input_hash=expected, outputs=outputs, finished_at=now(), error=None)
                context.checkpoint()
            previous.extend(row["outputs"])
        except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
            condition = "waiting" if isinstance(error, Waiting) else "blocked" if isinstance(error, ValueError) else "failed"
            code = str(error) if isinstance(error, (Blocked, Waiting)) and re.fullmatch(r"PIPELINE_[A-Z_]+", str(error)) else "PIPELINE_STAGE_FAILED"
            if isinstance(error, OSError):
                code = {5: "PIPELINE_WINDOWS_ACCESS_DENIED", 32: "PIPELINE_WINDOWS_SHARING_VIOLATION",
                        33: "PIPELINE_WINDOWS_LOCK_VIOLATION"}.get(getattr(error, "winerror", None), "PIPELINE_FILESYSTEM_ERROR")
            row.update(status=condition, error=code)
            state.update(status=condition, error={"stage": name, "code": code}, final_video=None)
            context.checkpoint()
            return _summary(store, state)
    if state["status"] != "completed":
        if "audio" in state["config"] or 'effects' in state['config']:
            result = json.loads(store.child("result.json").read_text(encoding="utf-8"))
            state["audio_validation"] = result["audio_validation"]
        state.update(status="completed", final_video=state["steps"]["render"]["outputs"][0]["path"], error=None)
        context.checkpoint()
    return _summary(store, state)


def run(run_id, topic, duration=24, *, mode="local-mock", ffmpeg=None, ffprobe=None, fake_scenario="normal", audio_config=None, layout_config=None, effects_config=None, image_config=None):
    if mode != "local-mock":
        raise ValueError("LOCAL_MOCK_ONLY")
    ffmpeg_path = resolve_tool(ffmpeg or os.environ.get("SUNNY_FFMPEG", "ffmpeg"))
    sibling = ffmpeg_path.with_name("ffprobe" + ffmpeg_path.suffix)
    ffprobe_path = resolve_tool(ffprobe or (str(sibling) if sibling.is_file() else "ffprobe"))
    if not DEFAULT_FONT.is_file():
        raise FileNotFoundError("KOREAN_FONT_REQUIRED")
    config = {"run_id": run_id, "topic": " ".join(topic.split()) if isinstance(topic, str) else topic,
              "duration": duration, "mode": mode, "tools": {"ffmpeg": str(ffmpeg_path), "ffprobe": str(ffprobe_path)},
              "fake_scenario": fake_scenario}
    store = PipelineStore(run_id)
    if image_config is not None and layout_config is None:
        from app.editor.local_reel import PROJECT_ROOT
        layout_config = PROJECT_ROOT / 'config/reels-layout.json'
    if layout_config is not None:
        expected_layout = None
        if store.path.exists():
            previous = store.read()["config"]
            if "layout" not in previous or {k:v for k,v in previous.items() if k not in ("audio", "layout", 'effects', 'images')} != config:
                raise ValueError("PIPELINE_INPUT_CHANGED_USE_NEW_RUN_ID")
            expected_layout = previous["layout"]
        config["layout"] = capture_layout(layout_config, expected=expected_layout)
    if effects_config is not None:
        from app.planner.reel_plan import create_plan
        expected_effects = None
        if store.path.exists():
            previous = store.read()['config']
            if 'effects' not in previous or {k:v for k,v in previous.items() if k not in ('audio','effects','images')} != config:
                raise ValueError('PIPELINE_INPUT_CHANGED_USE_NEW_RUN_ID')
            expected_effects = previous['effects']
        config['effects'] = capture_effects(effects_config, create_plan(config['topic'], duration), ffprobe_path, expected=expected_effects)
        if 'layout' not in config and any(s['animation']['type'] != 'static' for s in config['effects']['settings']['scenes']):
            raise ValueError('ANIMATION_LAYOUT_REQUIRED')
        if 'layout' in config:
            from app.editor.layout import bound_layout
            from app.editor.scene_effects import animation_filter
            for scene in config['effects']['settings']['scenes']:
                if scene['animation']['type'] != 'static':
                    animation_filter(bound_layout(config), scene['animation'])
    if image_config is not None:
        from app.planner.reel_plan import create_plan
        expected_images = None
        if store.path.exists():
            previous = store.read()['config']
            if 'images' not in previous or {k:v for k,v in previous.items() if k not in ('audio','images')} != config:
                raise ValueError('PIPELINE_INPUT_CHANGED_USE_NEW_RUN_ID')
            expected_images = previous['images']
        config['images'] = capture_images(image_config, create_plan(config['topic'], duration), ffmpeg_path, ffprobe_path, expected=expected_images)
    if audio_config is not None:
        expected_audio = None
        if store.path.exists():
            previous = store.read()["config"]
            if "audio" not in previous or {k:v for k,v in previous.items() if k != "audio"} != config:
                raise ValueError("PIPELINE_INPUT_CHANGED_USE_NEW_RUN_ID")
            expected_audio = previous["audio"]
        config["audio"] = capture_audio(audio_config, ffprobe_path, expected=expected_audio)
    validate_config(config)
    with store.locked():
        if store.path.exists():
            state = store.read()
            if state["config"] != config:
                raise ValueError("PIPELINE_INPUT_CHANGED_USE_NEW_RUN_ID")
        else:
            if store.output.exists():
                from app.editor.narration import prepared_output_matches
                if not prepared_output_matches(store.output, config):
                    raise ValueError("PIPELINE_EXISTING_OUTPUT_REQUIRES_REVIEW")
            if any(p.name != ".pipeline.lock" for p in store.root.iterdir()):
                raise ValueError("PIPELINE_EXISTING_FOLDER_REQUIRES_REVIEW")
            state = initial_state(config)
            store.save(state)
        return _drive(store, state)


def resume(run_id):
    store = PipelineStore(run_id)
    store.read()  # Missing/corrupt state must not create a folder or lock.
    with store.locked():
        return _drive(store, store.read(), allow_policy_retry=True)


def status(run_id):
    store = PipelineStore(run_id)
    return _summary(store, store.read())
