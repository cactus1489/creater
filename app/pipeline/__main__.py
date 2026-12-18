"""Local Mock pipeline CLI; no live execution option exists."""

import argparse
import json
import re
import sys

from app.pipeline.runner import run, resume, status


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m app.pipeline")
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("run", help="비개인 local-mock 릴스 제작")
    start.add_argument("--run-id", required=True)
    start.add_argument("--topic", required=True)
    start.add_argument("--duration", type=int, default=24)
    start.add_argument("--mode", choices=("local-mock",), default="local-mock")
    start.add_argument("--ffmpeg")
    start.add_argument("--ffprobe")
    start.add_argument("--audio-config", help="프로젝트 내부의 선택적 오디오 설정 JSON")
    start.add_argument("--layout-config", help="프로젝트 내부의 별도 안전 레이아웃 JSON")
    start.add_argument('--effects-config', help='장면별 애니메이션·로컬 효과음 JSON')
    start.add_argument('--image-config', help='로컬 이미지·Fixture 선택 및 공통 실사 스타일 JSON')
    start.add_argument("--fake-scenario", choices=("normal", "delayed", "unknown", "needs_login", "generation_failed", "download_failed"), default="normal")
    for command in (start, commands.add_parser("resume"), commands.add_parser("status")):
        if command is not start:
            command.add_argument("--run-id", required=True)
        command.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "run":
            report = run(args.run_id, args.topic, args.duration, mode=args.mode, ffmpeg=args.ffmpeg,
                         ffprobe=args.ffprobe, fake_scenario=args.fake_scenario, audio_config=args.audio_config,
                         layout_config=args.layout_config, effects_config=args.effects_config, image_config=args.image_config)
        else:
            report = (resume if args.command == "resume" else status)(args.run_id)
    except (OSError, RuntimeError, ValueError) as failure:
        code = str(failure) if re.fullmatch(r"PIPELINE_[A-Z_]+|FLOW_STORE_BUSY|LOCAL_MOCK_ONLY|SFX_[A-Z_]+|EFFECTS_[A-Z_]+|ANIMATION_[A-Z_]+", str(failure)) else "PIPELINE_COMMAND_FAILED"
        error = {"error": code, "message": "상태·입력 경로·도구·잠금 상태를 확인하세요. 기존 파일은 자동 삭제하지 않습니다."}
        print(json.dumps(error, ensure_ascii=False) if args.json else error["message"], file=sys.stdout if args.json else sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(f"local-mock | {report['run_id']} | {report['status']}")
        for name, row in report["steps"].items():
            print(f"{name:10} {row['status']:10} attempts={row['attempts']}" + (f" {row['error']}" if row['error'] else ""))
        if report["final_video"]:
            print(f"MP4: {report['final_video']}")
    return 0 if args.command == "status" or report["status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
