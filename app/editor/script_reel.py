"""Render a validated local Mock script into a new, traceable video job."""

import argparse
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unicodedata
import uuid

from app.editor.local_reel import (
    DEFAULT_FONT, OUTPUT_ROOT, PROJECT_ROOT, SUBTITLES, resolve_tool, run_tool, validate_probe,
)
from app.planner.reel_plan import JOBS_ROOT, validate_plan
from app.editor.scene_media import render_media_segments, resolve_scene_media
from app.editor.audio import load_audio_settings, resolve_audio_inputs, audio_arguments, validate_audio_probe


BACKGROUND_COLORS = ("1c2738", "233c40", "3e354a", "3d4030", "3c3040")


def load_script(path: Path) -> tuple[dict, bytes]:
    path = path.resolve()
    if not path.is_relative_to(JOBS_ROOT.resolve()) or path.suffix.lower() != ".json":
        raise ValueError("입력 대본은 프로젝트 jobs/ 안의 JSON이어야 합니다.")
    raw = path.read_bytes()
    plan = json.loads(raw.decode("utf-8-sig"))
    validate_plan(plan)
    return plan, raw


def _cells(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(char) in ("W", "F") else 1 for char in text)


def format_subtitle(text: str) -> str:
    """Wrap Korean text to ~15 full-width glyphs; show ASS syntax literally."""
    # Full-width equivalents cannot be interpreted as ASS overrides or \N.
    text = text.replace("\\", "＼").replace("{", "｛").replace("}", "｝")
    lines = []
    current = ""
    for word in text.split():
        if _cells(word) > 30:
            if current:
                lines.append(current)
                current = ""
            chunk = ""
            for char in word:
                if _cells(chunk + char) > 30:
                    lines.append(chunk)
                    chunk = ""
                chunk += char
            current = chunk
        elif current and _cells(current + " " + word) > 30:
            lines.append(current)
            current = word
        else:
            current = (current + " " + word).strip()
    if current:
        lines.append(current)
    if len(lines) > 6:
        raise ValueError("자막이 화면에 비해 너무 깁니다. 장면별 자막을 6줄 이내로 줄이세요.")
    return "\\N".join(lines)


def _ass_time(seconds: int) -> str:
    hours, remainder = divmod(seconds, 3600)
    minutes, remainder = divmod(remainder, 60)
    return f"{hours}:{minutes:02}:{remainder:02}.00"


def build_ass(plan: dict, *, layout=None) -> str:
    validate_plan(plan)
    if layout is not None:
        from app.editor.layout import build_layout_ass
        return build_layout_ass(plan, layout)
    # Reuse exactly the existing Korean font, sizes, alignment and margins.
    header = SUBTITLES.partition("Dialogue:")[0]
    events = [f"Dialogue: 0,0:00:00.00,{_ass_time(plan['duration_seconds'])},"
              "Label,,0,0,0,,MOCK · 로컬 샘플 / @in_._._sunny"]
    for scene in plan["scenes"]:
        events.append(
            f"Dialogue: 1,{_ass_time(scene['start_seconds'])},{_ass_time(scene['end_seconds'])},"
            f"Subtitle,,0,0,0,,{format_subtitle(scene['subtitle'])}"
        )
    return header + "\n".join(events) + "\n"


def validate_render_probe(data: dict, expected_duration: int, *, expect_audio: bool = False,
                          audio_tolerance: float = 0.1) -> dict:
    metadata = validate_probe(data, expected_duration=expected_duration)
    try:
        fps = Fraction(metadata["frame_rate"])
    except (ValueError, TypeError, ZeroDivisionError) as error:
        raise ValueError("프레임률을 확인할 수 없습니다.") from error
    if fps != 30:
        raise ValueError(f"영상 프레임률이 30fps가 아닙니다: {fps}")
    if expect_audio:
        metadata.update(validate_audio_probe(data, expected_duration, audio_tolerance))
    elif any(stream.get("codec_type") == "audio" for stream in data["streams"]):
        raise ValueError("이번 로컬 샘플은 무음 영상이어야 합니다.")
    return metadata


def render_script(script: Path, ffmpeg: str, ffprobe: str | None = None,
                  font: Path = DEFAULT_FONT, job_dir: Path | None = None,
                  allow_color_fallback: bool = False, *, audio_config: Path | None = None,
                  voice: str | None = None, background_music: str | None = None,
                  layout=None, layout_config: Path | None = None,
                  effects=None, effects_config: Path | None = None) -> dict:
    if sys.version_info < (3, 12):
        raise ValueError("Python 3.12 이상이 필요합니다. 프로젝트 .venv를 사용하세요.")
    script = script.resolve()
    plan, raw = load_script(script)
    source_hash = hashlib.sha256(raw).hexdigest()
    job_dir = (job_dir if job_dir is not None else OUTPUT_ROOT /
               f"{script.parent.name}-{script.stem}-{source_hash[:8]}-{uuid.uuid4().hex[:8]}").resolve()
    if not job_dir.is_relative_to(OUTPUT_ROOT.resolve()):
        raise ValueError("작업 폴더는 프로젝트 output/ 안이어야 합니다.")
    if job_dir.exists():
        raise FileExistsError(f"기존 작업 폴더를 덮어쓰지 않습니다: {job_dir}")
    from app.editor.layout import ReelLayout, capture_layout, layout_manifest
    layout_binding = None
    if layout_config is not None:
        if layout is not None:
            raise ValueError("LAYOUT_CONFIG_CONFLICT")
        layout_binding = capture_layout(layout_config)
        layout = ReelLayout.from_dict(layout_binding["settings"])
    if layout is not None and not isinstance(layout, ReelLayout):
        raise ValueError("LAYOUT_SETTINGS_INVALID")
    ass = build_ass(plan, layout=layout)
    ffmpeg_path = resolve_tool(ffmpeg)
    sibling = ffmpeg_path.with_name("ffprobe" + ffmpeg_path.suffix)
    ffprobe_path = resolve_tool(ffprobe or (str(sibling) if sibling.is_file() else "ffprobe"))
    font = font.resolve()
    if not font.is_file():
        raise FileNotFoundError(f"한국어 글꼴 파일을 찾을 수 없습니다: {font}")
    audio_settings, audio_base = load_audio_settings(script, audio_config, voice=voice,
                                                     background_music=background_music)
    from app.editor.narration import capture_narration
    narration = capture_narration(audio_config, audio_settings, audio_base, expected_plan=plan)
    audio_inputs = resolve_audio_inputs(audio_settings, audio_base, ffprobe_path)
    media = resolve_scene_media(plan, script, allow_color_fallback)
    from app.editor.scene_effects import capture_effects, effects_manifest
    if effects_config is not None:
        if effects is not None:
            raise ValueError('EFFECTS_CONFIG_CONFLICT')
        effects = capture_effects(effects_config, plan, ffprobe_path)
    elif effects is not None:
        effects = capture_effects(PROJECT_ROOT / effects['config_path'], plan, ffprobe_path, expected=effects)
    effects_proof = effects_manifest(plan, media, effects, layout) if effects is not None else None
    sound_inputs = effects['inputs'] if effects is not None else []
    from app.editor.editorial_layout import validate_media
    validate_media(layout,media,effects)
    has_audio = bool(audio_inputs or sound_inputs)
    for item, color in zip(media, BACKGROUND_COLORS):
        if item["type"] == "color":
            item["background_color"] = color

    job_dir.mkdir(parents=True, exist_ok=False)
    (job_dir / "script.json").write_bytes(raw)
    (job_dir / "subtitles.ass").write_text(ass, encoding="utf-8")
    if layout is not None:
        from app.pipeline.state_store import publish_json
        publish_json(job_dir / "layout_manifest.json", layout_manifest(plan, layout))
    if effects_proof is not None:
        from app.pipeline.state_store import publish_json
        publish_json(job_dir / 'effects_manifest.json', effects_proof)
    with (job_dir / "media_manifest.json").open("x", encoding="utf-8") as stream:
        json.dump({"source_script": str(script), "relative_path_base": str(script.parent),
                   "originals_copied": False, "scenes": media}, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    duration = plan["duration_seconds"]
    filters = []
    for scene, color in zip(plan["scenes"], BACKGROUND_COLORS):
        filters.append(
            f"drawbox=x=0:y=0:w=iw:h=ih:color=0x{color}:t=fill:"
            f"enable='gte(t,{scene['start_seconds']})*lt(t,{scene['end_seconds']})'"
        )
    filters.append("ass=filename=subtitles.ass:fontsdir=.")
    output = job_dir / "reel.mp4"
    with tempfile.TemporaryDirectory(prefix=".render-", dir=job_dir) as directory:
        scratch = Path(directory)
        (scratch / "subtitles.ass").write_text(ass, encoding="utf-8")
        shutil.copyfile(font, scratch / "korean.ttf")
        if any(item["type"] != "color" for item in media):
            render_media_segments(media, ffmpeg_path, scratch, **({"layout": layout} if layout is not None else {}),
                                  **({'effects': effects} if effects is not None else {}))
            inputs = ["-f", "concat", "-safe", "1", "-protocol_whitelist", "file,pipe", "-i", "scenes.txt"]
            video_filter = "ass=filename=subtitles.ass:fontsdir=."
        else:
            inputs = ["-f", "lavfi", "-i", f"color=c=0x1c2738:s=1080x1920:r=30:d={duration}"]
            video_filter = ",".join(filters)
        audio_sources, audio_options = audio_arguments(audio_inputs, audio_settings, duration,
                                                       **({'sound_effects': sound_inputs} if sound_inputs else {}))
        run_tool([
            str(ffmpeg_path), "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
            *inputs, *audio_sources, "-map", "0:v:0", "-vf", video_filter,
            "-t", str(duration), *audio_options, "-c:v", "libx264",
            "-preset", "fast", "-crf", "23", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", "render.mp4",
        ], cwd=scratch)
        video = scratch / "render.mp4"
        probe_data = json.loads(run_tool([
            str(ffprobe_path), "-v", "error", "-show_streams", "-show_format", "-of", "json", str(video),
        ]))
        metadata = validate_render_probe(probe_data, duration, expect_audio=has_audio,
                                         audio_tolerance=audio_settings.duration_tolerance_seconds)
        # Decode every frame and fail on errors before publishing the output.
        run_tool([str(ffmpeg_path), "-hide_banner", "-v", "error", "-xerror", "-nostdin",
                  "-i", str(video), "-map", "0:v:0",
                  *(["-map", "0:a:0"] if has_audio else []), "-f", "null", "-"])
        if capture_narration(audio_config, audio_settings, audio_base, expected=narration, expected_plan=plan) != narration:
            raise ValueError("NARRATION_BINDING_CHANGED")
        if layout_binding is not None:
            capture_layout(layout_config, expected=layout_binding)
        if effects is not None:
            capture_effects(PROJECT_ROOT / effects['config_path'], plan, ffprobe_path, expected=effects)
        os.link(video, output)
    report = {
        "status": "verified", "mock": True, "audio": has_audio,
        "audio_inputs": audio_inputs, "audio_settings": audio_settings.mix_settings(),
        "media_mode": "local_sources" if any(item["type"] != "color" for item in media) else "color_fallback",
        "source_script": str(script), "source_sha256": source_hash,
        "output": str(output), "planned_duration_seconds": duration,
        "full_decode_passed": True, **metadata,
        **({"narration": narration} if narration is not None else {}),
        **({"layout": layout.to_dict()} if layout is not None else {}),
        **({'effects': effects, 'sound_effects': sound_inputs} if effects is not None else {}),
        "scenes": [{"id": scene["id"], "start_seconds": scene["start_seconds"],
                    "end_seconds": scene["end_seconds"], **item}
                   for scene, item in zip(plan["scenes"], media)],
    }
    with (job_dir / "validation.json").open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="script.json을 로컬 자막·배경 영상으로 렌더링합니다.")
    parser.add_argument("--script", type=Path, required=True, help="jobs/ 안의 대본 JSON")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe")
    parser.add_argument("--font", type=Path, default=DEFAULT_FONT)
    parser.add_argument("--job-dir", type=Path, help="output/ 내부 새 작업 폴더 (기본 자동 생성)")
    parser.add_argument("--audio-config", type=Path, help="프로젝트 내부 오디오 JSON 설정")
    parser.add_argument("--voice", help="명시적인 로컬 내레이션 파일 경로")
    parser.add_argument("--background-music", help="명시적인 로컬 배경음악 파일 경로")
    parser.add_argument("--layout-config", type=Path, help="별도 안전 레이아웃 JSON (미지정 시 기존 방식)")
    parser.add_argument('--effects-config', type=Path, help='장면별 애니메이션·로컬 효과음 JSON')
    parser.add_argument("--allow-color-fallback", action="store_true",
                        help="미디어 누락 경고 후 해당 장면의 기존 배경색 렌더링을 명시적으로 허용")
    args = parser.parse_args()
    try:
        report = render_script(args.script, args.ffmpeg, args.ffprobe, args.font, args.job_dir,
                               args.allow_color_fallback, audio_config=args.audio_config,
                               voice=args.voice, background_music=args.background_music,
                               layout_config=args.layout_config, effects_config=args.effects_config)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"오류: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
