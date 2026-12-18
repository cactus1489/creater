"""Small bridges to existing modules. No live dispatch or identity resolution."""

from datetime import datetime, timezone
import json
from pathlib import Path

from app.editor.local_reel import DEFAULT_FONT, PROJECT_ROOT, run_tool
from app.editor.script_reel import build_ass, load_script, render_script, validate_render_probe
from app.editor.scene_media import resolve_scene_media
from app.flow.engine import FlowEngine
from app.flow.fake_adapter import FakeFlowAdapter
from app.flow.models import GenerationSettings, JobState, TaskSpec
from app.flow.policy import DailyLimits, PriceRule, RunApproval
from app.image_generator.mock_provider import MockImageProvider, validate_png
from app.image_generator.pipeline import run_pipeline
from app.image_generator.prompt_builder import build_prompts
from app.planner.reel_plan import create_plan, save_plan
from app.pipeline.models import Blocked, Waiting, digest
from app.pipeline.state_store import publish_json, file_hash
from app.pipeline.audio_binding import assert_current_audio, config_path, audio_summary
from app.editor.layout import assert_current_layout, bound_layout, layout_manifest
from app.editor.scene_effects import assert_current_effects, effects_manifest
from app.image_generator.scene_images import assert_current_images, prepare_scene_images, build_visual_bible, build_scene_prompts


def verify_video(path, config):
    audio = config.get("audio")
    expected_audio = bool((audio and audio["inputs"]) or config.get('effects',{}).get('inputs'))
    input_options = ["-protocol_whitelist", "file,pipe", "-format_whitelist", "mov"]
    data = json.loads(run_tool([config["tools"]["ffprobe"], "-v", "error", *input_options, "-show_streams",
                               "-show_format", "-of", "json", str(path)]))
    metadata = validate_render_probe(data, config["duration"], expect_audio=expected_audio,
        audio_tolerance=audio["settings"]["duration_tolerance_seconds"] if audio else 0.1)
    run_tool([config["tools"]["ffmpeg"], "-hide_banner", "-v", "error", "-xerror", "-nostdin",
              *input_options, "-i", str(path), "-map", "0:v:0",
              *(["-map", "0:a:0"] if expected_audio else []), "-f", "null", "-"])
    return {**metadata, "audio": expected_audio, "full_decode_passed": True}


def plan(context):
    path = context.store.child("script.json")
    expected = create_plan(context.config["topic"], context.config["duration"])
    if path.exists():
        existing, _ = load_script(path)
        if existing != expected:
            raise Blocked("PIPELINE_PLAN_CHANGED")
    else:
        save_plan(expected, path)
    return [path]


def requests(context):
    document, _ = load_script(context.store.child("script.json"))
    path = context.store.child("scene_requests.json")
    publish_json(path, {"schema_version": 1, "mode": "local-mock", "personal_references": False,
                        "external_api_used": False, **build_prompts(document)})
    if 'images' in context.config:
        assert_current_images(context.config)
        bible = build_visual_bible(document, context.config['images']['settings']['continuity'])
        visual = context.store.child('visual-bible.json')
        prompts = context.store.child('scene-image-prompts.json')
        publish_json(visual, bible)
        publish_json(prompts, build_scene_prompts(document, bible))
        return [path, visual, prompts]
    return [path]


def images(context):
    folder = context.store.child("media")
    if 'images' in context.config:
        assert_current_images(context.config)
        document, _ = load_script(context.store.child('script.json'))
        paths = prepare_scene_images(context.store.run_id, document, folder, context.config['images'])
        assert_current_images(context.config)
        return paths
    if (folder / ".generation.lock").exists():
        raise Blocked("PIPELINE_IMAGE_LOCK_REQUIRES_REVIEW")
    report = context.store.child("media/generation_report.json")
    # If no sealed stage receipt exists, delegate recovery and context checks to
    # the existing pipeline. It preserves successful images and also resumes pending rows.
    result = run_pipeline(context.store.child("script.json"), folder,
                          provider=MockImageProvider(), only_failed=False)
    if result.get("status") != "complete":
        raise RuntimeError("MOCK_IMAGES_INCOMPLETE")
    script = context.store.child("media/script.generated.json")
    document, _ = load_script(script)
    if document.get("image_generation", {}).get("kind") != "non_personal_fixture":
        raise Blocked("PIPELINE_MOCK_PROVENANCE_INVALID")
    paths = [report, script, folder / "source_script.json", folder / "image_prompts.json"]
    rows = result.get("scenes", [])
    if len(rows) != 5:
        raise Blocked("PIPELINE_MOCK_REPORT_INVALID")
    for index, (scene, row) in enumerate(zip(document["scenes"], rows), start=1):
        expected = f"images/scene_{index:02}.png"
        if scene.get("image_path") != expected or scene.get("video_path") or row.get("image_path") != expected:
            raise Blocked("PIPELINE_MOCK_MEDIA_PATH_INVALID")
        path = context.store.artifact_path(str(folder / expected))
        if row.get("status") != "success" or file_hash(path) != row.get("sha256"):
            raise Blocked("PIPELINE_MOCK_IMAGE_CHANGED")
        validate_png(path)
        paths.append(path)
    return paths


def flow(context):
    store = context.store.flow_store
    adapter = FakeFlowAdapter(context.store.flow_root / "backend", scenario=context.config["fake_scenario"])
    engine = FlowEngine(store, adapter,
        rules=[PriceRule("fake-image-v1", "image", "2", source="synthetic_fixture")],
        limits=DailyLimits(5, "10"))
    document = json.loads(context.store.child("scene_requests.json").read_text(encoding="utf-8"))
    rows, paths = [], []
    for prompt in document["scenes"]:
        prompt_hash = digest({"prompt": prompt["prompt"], "negative_prompt": prompt["negative_prompt"]})
        task = TaskSpec(f"scene_{prompt['scene_id']}_{prompt_hash[:20]}", datetime.now(timezone.utc).date().isoformat(),
                        prompt["scene_id"], prompt_hash, (digest("synthetic-no-personal-reference-v1"),),
                        GenerationSettings("fake-image-v1", "image"), project_id="local_mock")
        # Serialize lookup+register so concurrent runs with equal input share one operation.
        with context.store.flow_registration_lock():
            existing = store.read_snapshot() if store.path.exists() else {}
            matches = [job for job in existing.values() if job.task.input_key == task.input_key]
            job = matches[0] if matches else store.register(task, now=datetime.now(timezone.utc))
        if job.state == JobState.FAILED:
            raise Blocked("PIPELINE_FLOW_FAILURE_REQUIRES_REVIEW")
        approval = RunApproval(job.task.input_key, True, True, True, "google_flow",
                               ("reference_upload", "image_generation"), "synthetic_only")
        transient = {"JOB_IN_PROGRESS", "DAILY_GENERATION_LIMIT", "DAILY_BUDGET_EXCEEDED"}
        retry_blocked = (context.allow_policy_retry and job.state == JobState.BLOCKED
                         and isinstance(job.error, dict) and job.error.get("code") in transient)
        job = engine.tick(job.task.job_id, approval, retry_blocked=retry_blocked)
        if job.state == JobState.BLOCKED:
            raise Blocked("PIPELINE_FLOW_POLICY_BLOCKED")
        if job.state != JobState.DOWNLOADED:
            raise Waiting("PIPELINE_FLOW_WAITING_EXISTING_OPERATION")
        path = context.store.artifact_path(job.result_file_path)
        artifact = json.loads(path.read_text(encoding="utf-8"))
        if (artifact.get("not_media") is not True or artifact.get("kind") != "fake_flow_metadata_only"
                or artifact.get("asset_id") != job.asset_id or artifact.get("operation_key") != job.operation_key
                or artifact.get("outputs") != job.task.settings.outputs):
            raise Blocked("PIPELINE_FAKE_FLOW_ARTIFACT_INVALID")
        rows.append({"scene_id": prompt["scene_id"], "job_id": job.task.job_id, "not_media": True,
                     "asset_id": job.asset_id, "operation_key": job.operation_key,
                     "attempts": job.attempts, "path": context.store.relative(path)})
        paths.append(path)
    result = context.store.child("flow_results.json")
    publish_json(result, {"source": "fake_flow_metadata_only", "not_media": True,
                          "unit": "FLOW_CREDIT", "simulation": True, "jobs": rows})
    return [result, *paths]


def render_paths(context, directory):
    paths = [context.store.artifact_path(str(directory / name)) for name in
             ("reel.mp4", "script.json", "subtitles.ass", "media_manifest.json")]
    validation = context.store.artifact_path(str(directory / "validation.json"))
    if validation.exists():
        paths.append(validation)
    if "layout" in context.config:
        paths.append(context.store.artifact_path(str(directory / "layout_manifest.json")))
    if 'effects' in context.config:
        paths.append(context.store.artifact_path(str(directory / 'effects_manifest.json')))
    if "audio" in context.config or 'effects' in context.config:
        proof = context.store.child(f"audio_verified/{directory.name}.json")
        if proof.exists():
            paths.append(proof)
    return paths


def check_render_context(context, directory, script):
    _, copied_script, subtitles, manifest = render_paths(context, directory)[:4]
    if not all(path.is_file() for path in (copied_script, subtitles, manifest)):
        raise Blocked("PIPELINE_RENDER_CONTEXT_CHANGED")
    document, raw = load_script(script)
    if copied_script.read_bytes() != raw or subtitles.read_text(encoding="utf-8") != build_ass(document, layout=bound_layout(context.config)):
        raise Blocked("PIPELINE_RENDER_CONTEXT_CHANGED")
    if "layout" in context.config:
        snapshot = directory / "layout_manifest.json"
        if not snapshot.is_file() or json.loads(snapshot.read_text(encoding="utf-8")) != layout_manifest(document, bound_layout(context.config)):
            raise Blocked("PIPELINE_RENDER_CONTEXT_CHANGED")
    media = json.loads(manifest.read_text(encoding="utf-8"))
    if media.get("source_script") != str(script) or media.get("scenes") != resolve_scene_media(document, script):
        raise Blocked("PIPELINE_RENDER_CONTEXT_CHANGED")
    if 'effects' in context.config:
        snapshot = directory / 'effects_manifest.json'
        expected = effects_manifest(document, media['scenes'], context.config['effects'], bound_layout(context.config))
        if not snapshot.is_file() or json.loads(snapshot.read_text(encoding='utf-8')) != expected:
            raise Blocked('PIPELINE_RENDER_CONTEXT_CHANGED')


def _audio_proof(config, video):
    return {'audio_hash': digest(config.get('audio')), 'video_sha256': file_hash(video),
            **({'effects_hash': digest(config['effects'])} if 'effects' in config else {})}


def render(context):
    assert_current_audio(context.config)
    assert_current_layout(context.config)
    assert_current_effects(context.config)
    assert_current_images(context.config)
    script = context.store.child("media/script.generated.json")
    step = context.state["steps"]["render"]
    work = step["work"]
    if work is not None:
        directory = context.store.artifact_path(work)
        if context.store.child(f'images_rejected/{directory.name}.json').exists():
            raise Blocked('PIPELINE_IMAGES_RENDER_REQUIRES_NEW_RUN')
        if context.store.child(f'effects_rejected/{directory.name}.json').exists():
            raise Blocked('PIPELINE_EFFECTS_RENDER_REQUIRES_NEW_RUN')
        if context.store.child(f"layout_rejected/{directory.name}.json").exists():
            raise Blocked("PIPELINE_LAYOUT_RENDER_REQUIRES_NEW_RUN")
        if context.store.child(f"audio_rejected/{directory.name}.json").exists():
            raise Blocked("PIPELINE_AUDIO_RENDER_REQUIRES_NEW_RUN")
        video = context.store.artifact_path(str(directory / "reel.mp4"))
        if video.exists():
            if "audio" in context.config or 'effects' in context.config:
                proof = context.store.child(f"audio_verified/{directory.name}.json")
                expected = _audio_proof(context.config, video)
                if not proof.is_file() or json.loads(proof.read_text(encoding="utf-8")) != expected:
                    raise Blocked("PIPELINE_AUDIO_RENDER_UNVERIFIED")
            check_render_context(context, directory, script)
            verify_video(video, context.config)
            return render_paths(context, directory)
    # Preserve partial attempts without MP4; choose a fresh destination.
    number = step["attempts"]
    directory = context.store.output / f"render-{number:03}"
    while directory.exists():
        number += 1
        directory = context.store.output / f"render-{number:03}"
    step["work"] = context.store.relative(directory)
    context.checkpoint()
    try:
        render_script(script, context.config["tools"]["ffmpeg"], context.config["tools"]["ffprobe"],
                      job_dir=directory, **({"audio_config": config_path(context.config)} if "audio" in context.config else {}),
                      **({"layout": bound_layout(context.config)} if "layout" in context.config else {}),
                      **({'effects': context.config['effects']} if 'effects' in context.config else {}))
    finally:
        try:
            assert_current_images(context.config)
        except Blocked:
            publish_json(context.store.child(f'images_rejected/{directory.name}.json'),
                         {'code': 'PIPELINE_IMAGES_CHANGED_DURING_RENDER', 'work': step['work']})
            raise
        try:
            assert_current_audio(context.config)
        except Blocked:
            publish_json(context.store.child(f"audio_rejected/{directory.name}.json"),
                         {"code": "PIPELINE_AUDIO_CHANGED_DURING_RENDER", "work": step["work"]})
            raise
        try:
            assert_current_layout(context.config)
        except Blocked:
            publish_json(context.store.child(f"layout_rejected/{directory.name}.json"),
                         {"code": "PIPELINE_LAYOUT_CHANGED_DURING_RENDER", "work": step["work"]})
            raise
        try:
            assert_current_effects(context.config)
        except Blocked:
            publish_json(context.store.child(f'effects_rejected/{directory.name}.json'),
                         {'code': 'PIPELINE_EFFECTS_CHANGED_DURING_RENDER', 'work': step['work']})
            raise
        if "audio" in context.config or 'effects' in context.config:
            video = context.store.artifact_path(str(directory / "reel.mp4"))
            if video.is_file():
                publish_json(context.store.child(f"audio_verified/{directory.name}.json"),
                             _audio_proof(context.config, video))
    return render_paths(context, directory)


def verify(context):
    assert_current_audio(context.config)
    assert_current_layout(context.config)
    assert_current_effects(context.config)
    assert_current_images(context.config)
    video = context.store.artifact_path(context.state["steps"]["render"]["outputs"][0]["path"])
    metadata = verify_video(video, context.config)
    path = context.store.child("result.json")
    publish_json(path, {"schema_version": 1, "mode": "local-mock", "status": "verified",
                        "media_source": "local_scene_image_selection" if 'images' in context.config else "mock_image_provider", "flow_source": "fake_flow_metadata_only",
                        "external_api_used": False,
                        **({"layout": context.config["layout"]} if "layout" in context.config else {}),
                        **({'effects': context.config['effects']} if 'effects' in context.config else {}),
                        "personal_material_used": None if (context.config.get("audio", {}).get("inputs") or context.config.get('effects',{}).get('inputs')
                            or any(row['image_source']=='local_image' for row in context.config.get('images',{}).get('inputs',[]))) else False,
                        **({**audio_summary(context.config), "audio_validation": metadata} if "audio" in context.config or 'effects' in context.config else {}),
                        "output": context.store.relative(video), "sha256": file_hash(video), **metadata})
    return [path]


def execute(name, context):
    return {"plan": plan, "requests": requests, "images": images,
            "flow": flow, "render": render, "verify": verify}[name](context)
