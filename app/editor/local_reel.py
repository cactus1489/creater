"""Generate a silent local sample reel with FFmpeg; no API or asset access."""

import argparse
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


PROJECT_ROOT = Path(__file__).resolve().parents[2]
OUTPUT_ROOT = PROJECT_ROOT / "output"
DEFAULT_FONT = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts/malgun.ttf"

SUBTITLES = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Subtitle,Malgun Gothic,56,&H00FFFFFF,&H00FFFFFF,&H00101824,&H80000000,-1,0,0,0,100,100,0,0,1,3,1,2,90,90,240,1
Style: Label,Malgun Gothic,36,&H00DBE3EB,&H00FFFFFF,&H00101824,&H80000000,0,0,0,0,100,100,0,0,1,1,0,8,60,60,100,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:15.00,Label,,0,0,0,,MOCK · 로컬 샘플 / @in_._._sunny
Dialogue: 1,0:00:00.00,0:00:07.50,Subtitle,,0,0,0,,아침마다 밥 챙겨 먹기\\N귀찮지 않나요?
Dialogue: 1,0:00:07.50,0:00:15.00,Subtitle,,0,0,0,,저는 아침을 거르지 않는 것부터\\N시작했어요.
"""


def resolve_tool(value: str) -> Path:
    """Resolve an existing executable without downloading or changing PATH."""
    found = shutil.which(value)
    if not found:
        raise FileNotFoundError(f"실행 파일을 찾을 수 없습니다: {value}")
    return Path(found).resolve()


def run_tool(arguments: list[str], *, cwd: Path | None = None) -> str:
    try:
        result = subprocess.run(
            arguments, cwd=cwd, shell=False, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=180,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"도구 실행 제한 시간(180초)을 초과했습니다: {arguments[0]}") from error
    if result.returncode:
        raise RuntimeError(f"도구 실행 실패 ({result.returncode}):\n{result.stderr[-6000:]}")
    return result.stdout


def validate_probe(data: dict, expected_duration: float = 15) -> dict:
    """Validate reel properties, preserving the legacy 15-second default."""
    videos = [stream for stream in data.get("streams", [])
              if stream.get("codec_type") == "video"]
    if len(videos) != 1:
        raise ValueError("영상 스트림이 정확히 하나 있어야 합니다.")
    video = videos[0]
    for field, expected in (("width", 1080), ("height", 1920),
                            ("codec_name", "h264"), ("pix_fmt", "yuv420p")):
        if video.get(field) != expected:
            raise ValueError(f"영상 규격 불일치: {field}={video.get(field)!r}, 기대값={expected}")
    try:
        duration = float(data.get("format", {}).get("duration"))
    except (TypeError, ValueError) as error:
        raise ValueError("영상 길이를 확인할 수 없습니다.") from error
    if not math.isfinite(duration) or not expected_duration - 0.1 <= duration <= expected_duration + 0.1:
        raise ValueError(f"영상 길이가 {expected_duration}초 ±0.1초가 아닙니다: {duration}")
    return {
        "duration_seconds": duration, "width": video["width"],
        "height": video["height"], "codec": video["codec_name"],
        "pixel_format": video["pix_fmt"], "frame_rate": video.get("avg_frame_rate"),
    }


def render_reel(output: Path, ffmpeg: str, ffprobe: str | None, font: Path) -> dict:
    """Render, validate, and atomically publish one MP4 inside project output/."""
    if sys.version_info < (3, 12):
        raise RuntimeError("Python 3.12 이상이 필요합니다. 프로젝트 .venv를 사용하세요.")
    output = output.resolve()
    if not output.is_relative_to(OUTPUT_ROOT.resolve()) or output.suffix.lower() != ".mp4":
        raise ValueError("출력은 프로젝트 output/ 안의 .mp4 파일이어야 합니다.")
    if output.exists():
        raise FileExistsError(f"기존 결과를 덮어쓰지 않습니다: {output}")
    ffmpeg_path = resolve_tool(ffmpeg)
    # An explicit ffmpeg path can locate its matching ffprobe without PATH edits.
    sibling = ffmpeg_path.with_name("ffprobe" + ffmpeg_path.suffix)
    ffprobe_path = resolve_tool(ffprobe or (str(sibling) if sibling.is_file() else "ffprobe"))
    font = font.resolve()
    if not font.is_file():
        raise FileNotFoundError(f"한국어 글꼴 파일을 찾을 수 없습니다: {font}")

    output.parent.mkdir(parents=True, exist_ok=True)
    # Keep scratch on the same filesystem for an atomic, non-overwriting hard link.
    with tempfile.TemporaryDirectory(prefix=".local-reel-", dir=output.parent) as directory:
        scratch = Path(directory)
        (scratch / "subtitles.ass").write_text(SUBTITLES, encoding="utf-8")
        shutil.copyfile(font, scratch / "korean.ttf")
        run_tool([
            str(ffmpeg_path), "-hide_banner", "-loglevel", "error", "-nostdin", "-n",
            "-f", "lavfi", "-i", "color=c=0x1c2738:s=1080x1920:r=30:d=15",
            "-vf", "ass=filename=subtitles.ass:fontsdir=.",
            "-t", "15", "-an", "-c:v", "libx264", "-preset", "fast", "-crf", "23",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", "render.mp4",
        ], cwd=scratch)
        video = scratch / "render.mp4"
        raw_probe = run_tool([
            str(ffprobe_path), "-v", "error", "-show_streams", "-show_format",
            "-of", "json", str(video),
        ])
        metadata = validate_probe(json.loads(raw_probe))
        # Hard-link creation fails if output appears concurrently; no overwrite.
        os.link(video, output)

    return {"output": str(output), "mock": True, "audio": False, **metadata}


def main() -> int:
    parser = argparse.ArgumentParser(description="외부 AI 없이 15초 한국어 샘플 릴스를 만듭니다.")
    parser.add_argument("--ffmpeg", default="ffmpeg", help="기존 ffmpeg 실행 파일 경로")
    parser.add_argument("--ffprobe", help="ffprobe 경로 (미지정 시 ffmpeg와 같은 폴더 또는 PATH)")
    parser.add_argument("--font", type=Path, default=DEFAULT_FONT, help="한국어 글꼴 파일 경로")
    parser.add_argument("--output", type=Path, default=OUTPUT_ROOT / "test_reel.mp4")
    args = parser.parse_args()
    try:
        result = render_reel(args.output, args.ffmpeg, args.ffprobe, args.font)
    except (OSError, RuntimeError, ValueError) as error:
        print(f"오류: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
