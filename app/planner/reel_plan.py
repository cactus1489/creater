"""Plan Korean reel scripts locally, without invoking a renderer or API."""

import argparse
import json
import os
from pathlib import Path
import sys
import tempfile
import unicodedata

from app.script_writer.mock_provider import MockScriptProvider
from app.script_writer.providers import ScriptProvider


PROJECT_ROOT = Path(__file__).resolve().parents[2]
JOBS_ROOT = PROJECT_ROOT / "jobs"
ROLES = ("hook", "empathy", "information", "practice", "cta")
VIDEO_SETTINGS = {
    "width": 1080, "height": 1920, "fps": 30, "aspect_ratio": "9:16",
    "codec": "h264", "pixel_format": "yuv420p", "subtitle_position": "bottom",
}


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def create_plan(topic: str, duration: int = 24, provider: ScriptProvider | None = None) -> dict:
    if not isinstance(topic, str):
        raise ValueError("주제는 문자열이어야 합니다.")
    if any(unicodedata.category(char).startswith("C") and not char.isspace() for char in topic):
        raise ValueError("주제에 제어 문자를 넣을 수 없습니다.")
    topic = " ".join(topic.split())
    if not 1 <= len(topic) <= 40:
        raise ValueError("주제는 공백 정리 후 1~40자로 입력하세요.")
    if type(duration) is not int or not 20 <= duration <= 30:
        raise ValueError("영상 길이는 20~30초 사이의 정수여야 합니다.")
    provider = provider if provider is not None else MockScriptProvider()
    if provider.mode != "mock":
        raise ValueError("현재는 Mock Provider만 허용합니다. 외부 API는 연결하지 않습니다.")
    draft = provider.generate(topic)
    if len(draft.lines) != 5 or len(draft.visuals) != 5:
        raise ValueError("Provider는 5개의 대본과 영상 설명을 반환해야 합니다.")
    remaining = duration - 11  # Hook 3s, empathy 4s, CTA 4s.
    durations = (3, 4, remaining // 2, remaining - remaining // 2, 4)
    scenes = []
    start = 0
    for index, (role, seconds, line, visual) in enumerate(
            zip(ROLES, durations, draft.lines, draft.visuals), start=1):
        scenes.append({
            "id": index, "role": role, "start_seconds": start,
            "end_seconds": start + seconds, "duration_seconds": seconds,
            "narration": line, "subtitle": line, "video_description": visual,
            "video_prompt": f"9:16 세로, 자연스럽고 친근한 직장인 일상. {visual}. 과장 없는 일상 브이로그 분위기.",
        })
        start += seconds
    plan = {
        "schema_version": 1, "provider": provider.name, "mode": provider.mode,
        "external_api_used": False, "requires_review": True,
        "account": "@in_._._sunny", "language": "ko", "topic": topic,
        "template_key": draft.template_key, "title": draft.title,
        "hook": draft.lines[0], "full_script": "\n".join(draft.lines),
        "duration_seconds": duration, "timing_basis": "planned_not_measured",
        "video_settings": dict(VIDEO_SETTINGS), "scenes": scenes,
        "caption": draft.caption, "hashtags": list(draft.hashtags),
    }
    validate_plan(plan)
    return plan


def validate_plan(plan: dict) -> None:
    """Validate the schema and timing contract before JSON is persisted."""
    if not isinstance(plan, dict) or plan.get("schema_version") != 1:
        raise ValueError("지원하지 않는 대본 JSON 형식입니다.")
    for field in ("provider", "topic", "template_key", "title", "hook", "full_script", "caption"):
        if not _text(plan.get(field)):
            raise ValueError(f"필수 대본 항목이 비어 있습니다: {field}")
    if (plan.get("mode") != "mock" or plan.get("external_api_used") is not False
            or plan.get("account") != "@in_._._sunny" or plan.get("language") != "ko"):
        raise ValueError("Mock 한국어 콘텐츠의 계정·Provider 정보가 올바르지 않습니다.")
    duration = plan.get("duration_seconds")
    if type(duration) is not int or not 20 <= duration <= 30:
        raise ValueError("영상 길이는 20~30초 사이의 정수여야 합니다.")
    if plan.get("video_settings") != VIDEO_SETTINGS:
        raise ValueError("영상 설정은 1080×1920, 30fps, 하단 자막이어야 합니다.")
    scenes = plan.get("scenes")
    if not isinstance(scenes, list) or len(scenes) != 5:
        raise ValueError("대본에는 5개 장면이 필요합니다.")
    end = 0
    for index, (scene, role) in enumerate(zip(scenes, ROLES), start=1):
        if not isinstance(scene, dict) or scene.get("id") != index or scene.get("role") != role:
            raise ValueError("장면 순서가 올바르지 않습니다.")
        for field in ("start_seconds", "end_seconds", "duration_seconds"):
            if type(scene.get(field)) is not int:
                raise ValueError(f"장면 시간은 정수여야 합니다: {field}")
        seconds = scene["duration_seconds"]
        if seconds <= 0 or scene["start_seconds"] != end or scene["end_seconds"] != end + seconds:
            raise ValueError("장면 시간에 공백·겹침 또는 잘못된 길이가 있습니다.")
        for field in ("narration", "subtitle", "video_description", "video_prompt"):
            if not _text(scene.get(field)):
                raise ValueError(f"장면 필수 항목이 비어 있습니다: {field}")
        end = scene["end_seconds"]
    if scenes[0]["end_seconds"] != 3 or end != duration:
        raise ValueError("첫 후킹은 3초이며 전체 장면 길이는 영상 길이와 같아야 합니다.")
    if plan["hook"] != scenes[0]["narration"] or plan["full_script"] != "\n".join(s["narration"] for s in scenes):
        raise ValueError("전체 대본·후킹과 장면별 대본이 일치하지 않습니다.")
    tags = plan.get("hashtags")
    if (not isinstance(tags, list) or not tags
            or any(not isinstance(tag, str) or not tag.startswith("#")
                   or not tag[1:].replace("_", "").isalnum() for tag in tags)):
        raise ValueError("해시태그는 #으로 시작하는 문자열 목록이어야 합니다.")


def save_plan(plan: dict, output: Path | None = None) -> Path:
    """Save UTF-8 JSON inside jobs/, refusing existing files including races."""
    output = (output if output is not None else JOBS_ROOT / "latest/script.json").resolve()
    if not output.is_relative_to(JOBS_ROOT.resolve()) or output.suffix.lower() != ".json":
        raise ValueError("대본 출력은 프로젝트 jobs/ 안의 .json 파일이어야 합니다.")
    if output.exists():
        raise FileExistsError(f"기존 대본을 덮어쓰지 않습니다. --output으로 새 경로를 지정하세요: {output}")
    validate_plan(plan)
    serialized = json.dumps(plan, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".script-", dir=output.parent) as directory:
        temporary = Path(directory) / "script.json"
        temporary.write_text(serialized, encoding="utf-8")
        os.link(temporary, output)
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description="템플릿 Mock 모드로 한국어 릴스 대본을 기획합니다.")
    parser.add_argument("--topic", required=True, help="릴스 주제 (1~40자)")
    parser.add_argument("--duration", type=int, default=24, help="20~30초 사이 정수 (기본 24)")
    parser.add_argument("--output", type=Path, help="jobs/ 내부 새 JSON 경로 (기본 jobs/latest/script.json)")
    args = parser.parse_args()
    try:
        if sys.version_info < (3, 12):
            raise ValueError("Python 3.12 이상이 필요합니다. 프로젝트 .venv를 사용하세요.")
        plan = create_plan(args.topic, args.duration)
        output = save_plan(plan, args.output)
    except (OSError, ValueError) as error:
        print(f"오류: {error}", file=sys.stderr)
        return 1
    print(json.dumps({"output": str(output), "mode": plan["mode"], "title": plan["title"],
                      "duration_seconds": plan["duration_seconds"], "scene_count": len(plan["scenes"])},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
