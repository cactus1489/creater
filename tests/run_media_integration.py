"""Opt-in real FFmpeg checks using clearly synthetic, non-personal test patterns.

Run from project root: .venv/Scripts/python.exe tests/run_media_integration.py --ffmpeg PATH
The fresh jobs/media_validation workspace and output folders are never overwritten.
"""

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from app.editor.script_reel import render_script


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write_test_pattern(path, index):
    """PPM fixture: a landscape gradient with a central geometric marker."""
    width, height = 960, 540
    palettes = ((35, 85, 115), (105, 55, 65), (65, 105, 50))
    red, green, blue = palettes[index]
    pixels = bytearray()
    for y in range(height):
        for x in range(width):
            if (x - width // 2) ** 2 + (y - height // 2) ** 2 < 95 ** 2:
                color = (210 - index * 30, 175 + index * 20, 75 + index * 55)
            elif abs(x - width // 2) < 7 or abs(y - height // 2) < 7:
                color = (240, 240, 240)
            else:
                color = (red + x // 30, green + y // 30, blue + x // 60)
            pixels.extend(color)
    with path.open("xb") as stream:
        stream.write(f"P6\n{width} {height}\n255\n".encode("ascii"))
        stream.write(pixels)


def frame_pixel(ffmpeg, path, seconds, x=400, y=600):
    result = subprocess.run([str(ffmpeg), "-v", "error", "-nostdin", "-ss", str(seconds),
                             "-i", str(path), "-frames:v", "1", "-vf", f"crop=2:2:{x}:{y}",
                             "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"],
                            capture_output=True, check=True, timeout=30)
    assert len(result.stdout) == 12
    return tuple(result.stdout[:3])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ffmpeg", type=Path, required=True)
    parser.add_argument("--name", default="media_validation", help="Fresh workspace/output suffix")
    args = parser.parse_args()
    ffmpeg = args.ffmpeg.resolve()
    if not args.name.replace("_", "").replace("-", "").isalnum():
        raise ValueError("Name must contain only letters, digits, hyphens or underscores")
    workspace = PROJECT_ROOT / "jobs" / args.name
    destinations = [PROJECT_ROOT / "output" / f"{args.name}-{case}" for case in
                    ("single-image", "three-images", "video-mixed")]
    if workspace.exists() or any(path.exists() for path in destinations):
        raise FileExistsError("Integration workspace/output already exists; preserve it and choose a fresh --name.")
    workspace.mkdir()
    media_dir = workspace / "media"
    media_dir.mkdir()
    images = [media_dir / f"TEST_PATTERN_{index + 1:02}.ppm" for index in range(3)]
    for index, path in enumerate(images):
        write_test_pattern(path, index)
    clip = media_dir / "TEST_VIDEO_2_SECONDS.mp4"
    subprocess.run([str(ffmpeg), "-hide_banner", "-v", "error", "-nostdin", "-n", "-f", "lavfi",
                    "-i", "testsrc2=s=640x360:r=24:d=2", "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    str(clip)], check=True, timeout=60)
    originals = {str(path): file_hash(path) for path in (*images, clip)}
    base = json.loads((PROJECT_ROOT / "jobs/latest/script.json").read_text(encoding="utf-8"))
    reports = []
    for case, output in zip(("single", "three", "mixed"), destinations):
        plan = json.loads(json.dumps(base))
        for index, scene in enumerate(plan["scenes"]):
            image = images[0] if case == "single" else images[index % 3]
            scene["image_path"] = "media/" + image.name
        if case == "mixed":
            plan["scenes"][0].pop("image_path")
            plan["scenes"][0]["video_path"] = "media/" + clip.name
        source = workspace / f"{case}.json"
        with source.open("x", encoding="utf-8") as stream:
            json.dump(plan, stream, ensure_ascii=False, indent=2)
        report = render_script(source, str(ffmpeg), job_dir=output)
        assert report["duration_seconds"] == 24
        assert report["full_decode_passed"] and report["media_mode"] == "local_sources"
        video = Path(report["output"])
        colors = [frame_pixel(ffmpeg, video, t) for t in (1, 5, 10, 16, 22)]
        if case == "single":
            assert all(max(abs(a - b) for a, b in zip(colors[0], color)) <= 4 for color in colors)
        else:
            assert len(set(colors[1:3])) == 2, colors
        if case == "mixed":
            # 2.5 seconds exceeds the source's 2 seconds; matching 0.5s proves looping.
            first = frame_pixel(ffmpeg, video, 0.5)
            repeated = frame_pixel(ffmpeg, video, 2.5)
            assert max(abs(a - b) for a, b in zip(first, repeated)) <= 5, (first, repeated)
        for original, expected in originals.items():
            assert file_hash(Path(original)) == expected
        assert not any(output.glob("*.ppm"))
        reports.append({"case": case, "output": str(video), "duration": report["duration_seconds"],
                        "full_decode_passed": True, "scene_pixels": colors})
        print(f"PASS {case}: {video}", flush=True)
    with (workspace / "integration_results.json").open("x", encoding="utf-8") as stream:
        json.dump({"fixture_type": "NON_PERSONAL_TEST_PATTERNS", "original_sha256": originals,
                   "results": reports}, stream, ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
