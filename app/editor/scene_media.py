"""Read local scene media in place; never copy, edit or download originals."""

import hashlib
from pathlib import Path
import sys

from app.editor.local_reel import PROJECT_ROOT, run_tool


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".ppm"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"}


def resolve_scene_media(plan: dict, script: Path, allow_color_fallback: bool = False) -> list[dict]:
    base = script.resolve().parent
    media = []
    missing = []
    hashes = {}
    for scene in plan["scenes"]:
        fields = [field for field in ("image_path", "video_path")
                  if scene.get(field) is not None and scene.get(field) != ""]
        if len(fields) > 1:
            raise ValueError(f"장면 {scene['id']}: image_path와 video_path 중 하나만 지정하세요.")
        record = {"scene_id": scene["id"], "duration_seconds": scene["duration_seconds"]}
        if not fields:
            expected = base / "media" / f"scene_{scene['id']:02}.jpg"
            missing.append(f"장면 {scene['id']}: image_path 또는 video_path 필요. 예: {expected}")
            record.update(type="color", path=None)
        else:
            field = fields[0]
            declared = scene[field]
            if not isinstance(declared, str) or not declared.strip():
                raise ValueError(f"장면 {scene['id']}: {field}는 파일 경로 문자열이어야 합니다.")
            if "://" in declared or declared.startswith(("//", "\\\\")):
                raise ValueError(f"장면 {scene['id']}: 외부 URL/네트워크 경로는 사용할 수 없습니다.")
            path = Path(declared)
            path = (path if path.is_absolute() else base / path).resolve()
            if not path.is_relative_to(PROJECT_ROOT.resolve()):
                raise ValueError(f"장면 {scene['id']}: 미디어는 프로젝트 내부 파일이어야 합니다: {path}")
            kind = "image" if field == "image_path" else "video"
            extensions = IMAGE_EXTENSIONS if kind == "image" else VIDEO_EXTENSIONS
            if path.suffix.lower() not in extensions:
                raise ValueError(f"장면 {scene['id']}: 지원하지 않는 {field} 확장자: {path.suffix}")
            if not path.is_file():
                missing.append(f"장면 {scene['id']}: {field} 파일 없음: {path}")
                record.update(type="color", path=None, declared_path=declared)
            else:
                if path not in hashes:
                    with path.open("rb") as stream:
                        hashes[path] = hashlib.file_digest(stream, "sha256").hexdigest()
                record.update(type=kind, path=str(path), declared_path=declared, sha256=hashes[path])
        media.append(record)
    if missing:
        message = "미디어 누락 경고:\n" + "\n".join(missing)
        if not allow_color_fallback:
            raise FileNotFoundError(message + "\n렌더링을 중단합니다. 파일 경로를 지정하세요. "
                                    "기존 배경 테스트는 --allow-color-fallback으로 명시합니다.")
        print(message + "\n명시한 --allow-color-fallback에 따라 누락 장면만 배경색을 사용합니다.",
              file=sys.stderr)
    return media


def render_media_segments(media: list[dict], ffmpeg: Path, scratch: Path, *, layout=None, effects=None) -> Path:
    """Normalize each scene locally; trim long clips and repeat short clips."""
    entries = []
    for index, item in enumerate(media, start=1):
        duration = item["duration_seconds"]
        if item["type"] == "image":
            inputs = ["-loop", "1", "-framerate", "30", "-protocol_whitelist", "file,pipe",
                      "-i", item["path"]]
        elif item["type"] == "video":
            inputs = ["-protocol_whitelist", "file,pipe", "-i", item["path"]]
        else:
            inputs = ["-f", "lavfi", "-i", f"color=c=0x{item['background_color']}:s=1080x1920:r=30:d={duration}"]
        name = f"scene-{index}.mp4"
        normalized = f"video-normalized-{index}.mp4" if item["type"] == "video" else name
        video_filter = ("scale=1080:1920:force_original_aspect_ratio=increase:force_divisible_by=2:reset_sar=1,"
                        "crop=1080:1920,setsar=1,fps=30,setpts=PTS-STARTPTS")
        if layout is not None:
            from app.editor.layout import media_filter
            video_filter = media_filter(layout,scene_id=item.get('scene_id',index))
        if effects is not None and item['type'] == 'image':
            from app.editor.scene_effects import animation_filter, _animation
            cue = effects['settings']['scenes'][item.get('scene_id', index)-1]['animation']
            cue = _animation(cue, duration*1000)
            if cue['type'] != 'static':
                video_filter = animation_filter(layout, cue,scene_id=item.get('scene_id',index))
        run_tool([
            str(ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin", "-n", *inputs,
            "-map", "0:v:0", "-vf",
            video_filter,
            "-t", str(duration), "-an", "-c:v", "libx264", "-preset", "fast", "-crf", "23",
            "-pix_fmt", "yuv420p", normalized,
        ], cwd=scratch)
        if item["type"] == "video":
            # Normalize without audio first: a longer source audio track must not
            # stretch the loop interval or freeze the last video frame.
            run_tool([str(ffmpeg), "-hide_banner", "-v", "error", "-nostdin", "-n",
                      "-stream_loop", "-1", "-i", normalized, "-map", "0:v:0",
                      "-t", str(duration), "-an", "-c:v", "copy", name], cwd=scratch)
        entries.append(f"file '{name}'")
    concat = scratch / "scenes.txt"
    concat.write_text("\n".join(entries) + "\n", encoding="utf-8")
    return concat
