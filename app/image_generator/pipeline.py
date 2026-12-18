"""Generate offline Mock scene images and publish a separate renderer-ready JSON."""

import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time

from app.editor.scene_media import resolve_scene_media
from app.editor.script_reel import load_script
from app.image_generator.base import BaseImageProvider, ImageRequest
from app.image_generator.mock_provider import MockImageProvider, validate_png
from app.image_generator.prompt_builder import build_prompts
from app.planner.reel_plan import JOBS_ROOT, validate_plan
from app.identity.authorization import guard_image_request
from app.identity.store import SubjectStore


def _json(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _immutable(path: Path, raw: bytes) -> None:
    if path.exists():
        if path.read_bytes() != raw:
            raise ValueError(f"기존 파일 내용이 다릅니다. 새 출력 폴더를 사용하세요: {path.name}")
        return
    with path.open("xb") as stream:
        stream.write(raw)


def _save_report(path: Path, report: dict) -> None:
    def check_context():
        if path.exists():
            previous = json.loads(path.read_text(encoding="utf-8"))
            if previous.get("context_hash") != report["context_hash"]:
                raise ValueError("다른 실행의 보고서를 덮어쓸 수 없습니다.")

    check_context()
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(_json(report))
            stream.flush()
            os.fsync(stream.fileno())
        # The temporary handle is closed before replacement. Windows scanners or
        # readers without delete sharing can still briefly deny this operation.
        for attempt in range(4):
            check_context()  # A different job's report must not be replaced on retry.
            try:
                os.replace(temporary, path)
                break
            except PermissionError as error:
                if getattr(error, "winerror", None) not in (5, 32, 33):
                    raise
                if attempt == 3:
                    raise PermissionError(
                        "REPORT_REPLACE_BLOCKED: 보고서 교체가 4회 거부됐습니다. "
                        "기존 보고서를 유지했습니다. 파일 잠금·쓰기 권한을 확인하세요."
                    ) from error
                time.sleep(0.05 * (2 ** attempt))
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def _safe_failure(error: Exception) -> dict:
    # Never persist arbitrary exception messages or provider response bodies.
    if isinstance(error, FileExistsError):
        return {"code": "existing_image", "reason": "기존 이미지가 있어 덮어쓰지 않았습니다. 새 출력 폴더를 사용하세요."}
    if isinstance(error, OSError):
        return {"code": "filesystem_error", "reason": "이미지 파일 쓰기 실패. 파일 권한·디스크 공간을 확인하세요."}
    if isinstance(error, ValueError):
        return {"code": "invalid_image", "reason": "Provider 결과의 PNG 형식·크기 검증에 실패했습니다."}
    return {"code": "provider_error", "reason": f"{type(error).__name__}: Provider 이미지 생성 실패. 구현과 설정을 확인하세요."}


def select_provider(name: str) -> BaseImageProvider:
    if name == "gemini":
        from app.image_generator.gemini_provider import GeminiImageProvider
        return GeminiImageProvider()
    if name != "mock":
        raise ValueError("현재는 mock Provider만 지원합니다. 실제 서비스 연결은 별도 승인 후 구현해야 합니다.")
    return MockImageProvider()


def run_pipeline(script: Path, output_dir: Path | None = None,
                 provider: BaseImageProvider | None = None,
                 only_failed: bool = False, dry_run: bool = False, *,
                 subject_id: str | None = None, reference_set_id: str | None = None,
                 consent_id: str | None = None, allow_hair_change: bool = False,
                 identity_store: SubjectStore | None = None) -> dict:
    if sys.version_info < (3, 12):
        raise ValueError("Python 3.12 이상이 필요합니다.")
    provider = provider if provider is not None else select_provider(os.environ.get("SUNNY_IMAGE_PROVIDER", "mock"))
    if provider.uses_network is not False or provider.mode != "mock" or provider.name != "mock":
        raise ValueError("외부 Provider 호출은 비활성화돼 있습니다. 현재는 mock만 허용합니다.")
    script = script.resolve()
    plan, source = load_script(script)
    identity = guard_image_request(ImageRequest(0, "", "", subject_id=subject_id,
                                                reference_set_id=reference_set_id, consent_id=consent_id,
                                                allow_hair_change=allow_hair_change), identity_store)
    prompts = build_prompts(plan)
    context = {"schema_version": 1, "source_script": str(script), "source_sha256": _hash(source),
               "provider": provider.name, "mode": "mock", "mock_kind": "non_personal_fixture",
               "width": 540, "height": 960, **prompts}
    if identity is not None:
        context["identity"] = identity
    context_hash = _hash(_json(context))
    output = (output_dir if output_dir is not None else JOBS_ROOT /
              f"{script.parent.name}-images-{_hash(source)[:8]}").resolve()
    if not output.is_relative_to(JOBS_ROOT.resolve()) or output in (JOBS_ROOT.resolve(), script.parent):
        raise ValueError("출력은 jobs/ 내부의 별도 이미지 작업 폴더여야 합니다.")
    report_path = output / "generation_report.json"
    if only_failed and not report_path.is_file():
        raise ValueError("--only-failed에는 기존 generation_report.json이 필요합니다.")
    if dry_run:
        return {"status": "dry_run", "provider": "mock", "output_dir": str(output), "prompts": prompts}
    if output.exists() and not report_path.exists() and any(output.iterdir()):
        raise FileExistsError("기존 파일이 있는 폴더입니다. 새 --output-dir을 지정하세요.")
    output.mkdir(parents=True, exist_ok=True)
    lock = output / ".generation.lock"
    with lock.open("x", encoding="utf-8") as stream:
        stream.write(str(os.getpid()))
    try:
        images = output / "images"
        if not images.resolve().is_relative_to(output):
            raise ValueError("이미지 폴더가 작업 폴더 밖을 가리킵니다.")
        previous = None
        if report_path.exists():
            previous = json.loads(report_path.read_text(encoding="utf-8"))
            if previous.get("context_hash") != context_hash:
                raise ValueError("입력·프롬프트·Provider가 바뀌었습니다. 새 출력 폴더를 사용하세요.")
            rows = previous.get("scenes")
            if (not isinstance(rows, list) or len(rows) != len(plan["scenes"])
                    or [row.get("scene_id") for row in rows] != [s["id"] for s in plan["scenes"]]
                    or any(row.get("status") not in ("pending", "failed", "success") for row in rows)):
                raise ValueError("보고서의 장면 상태가 손상됐습니다. 새 출력 폴더를 사용하세요.")
            for row in rows:
                if row["status"] == "success":
                    if row.get("image_path") != f"images/scene_{row['scene_id']:02}.png":
                        raise ValueError(f"보고서의 이미지 경로가 장면 번호와 다릅니다: 장면 {row['scene_id']}. 새 출력 폴더를 사용하세요.")
                    image = images / f"scene_{row['scene_id']:02}.png"
                    if not image.is_file() or _hash(image.read_bytes()) != row.get("sha256"):
                        raise ValueError(f"성공 이미지가 누락되거나 변경됐습니다: 장면 {row['scene_id']}. 새 출력 폴더를 사용하세요.")
                    validate_png(image)
        else:
            rows = [{"scene_id": scene["id"], "status": "pending"} for scene in plan["scenes"]]
        images.mkdir(exist_ok=True)
        _immutable(output / "source_script.json", source)
        _immutable(output / "image_prompts.json", _json(context))
        attempt = previous.get("attempt", 0) + 1 if previous else 1
        report = {"schema_version": 1, "context_hash": context_hash, "source_sha256": _hash(source),
                  "provider": "mock", "mode": "mock", "mock_kind": "non_personal_fixture",
                  "external_api_used": False, "attempt": attempt, "status": "running", "scenes": rows}
        _save_report(report_path, report)
        generated, reused = 0, 0
        for prompt, row in zip(prompts["scenes"], rows):
            if row["status"] == "success":
                reused += 1
                continue
            if only_failed and row["status"] != "failed":
                continue
            image = images / f"scene_{row['scene_id']:02}.png"
            try:
                if image.exists():
                    raise FileExistsError("Existing image")
                with tempfile.TemporaryDirectory(prefix=".generate-", dir=output) as directory:
                    temporary = Path(directory) / "scene.png"
                    request = ImageRequest(row["scene_id"], prompt["prompt"], prompt["negative_prompt"])
                    if identity is not None:
                        request = ImageRequest(row["scene_id"], prompt["prompt"], prompt["negative_prompt"],
                                               subject_id=subject_id, reference_set_id=reference_set_id,
                                               consent_id=consent_id, allow_hair_change=allow_hair_change)
                    provider.generate(request, temporary)
                    validate_png(temporary, request.width, request.height)
                    digest = _hash(temporary.read_bytes())
                    os.link(temporary, image)
                row.clear()
                row.update(scene_id=prompt["scene_id"], status="success", image_path=f"images/{image.name}",
                           sha256=digest, mock=True)
                generated += 1
            except Exception as error:
                row.clear()
                row.update(scene_id=prompt["scene_id"], status="failed", error=_safe_failure(error))
            _save_report(report_path, report)
        failed = [row["scene_id"] for row in rows if row["status"] == "failed"]
        complete = all(row["status"] == "success" for row in rows)
        generated_script = output / "script.generated.json"
        if complete:
            result = copy.deepcopy(plan)
            for scene, row in zip(result["scenes"], rows):
                scene.pop("video_path", None)
                scene["image_path"] = row["image_path"]
            result["image_generation"] = {"provider": "mock", "mode": "mock",
                                          "kind": "non_personal_fixture", "source_sha256": _hash(source)}
            if identity is not None:
                result["identity"] = identity
            validate_plan(result)
            resolve_scene_media(result, generated_script)
            _immutable(generated_script, _json(result))
            # Read the published file through the exact renderer input boundary.
            validated, _ = load_script(generated_script)
            resolve_scene_media(validated, generated_script)
        report.update(status="complete" if complete else "partial", generated_count=generated,
                      reused_count=reused, failed_scene_ids=failed,
                      generated_script=str(generated_script) if complete else None)
        _save_report(report_path, report)
        reports = output / "reports"
        reports.mkdir(exist_ok=True)
        _immutable(reports / f"attempt_{attempt:03}.json", _json(report))
        return {**report, "report_path": str(report_path), "output_dir": str(output)}
    finally:
        lock.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description="외부 API 없이 장면별 Mock 테스트 PNG와 결과 JSON을 생성합니다.")
    parser.add_argument("--script", type=Path, required=True)
    parser.add_argument("--provider", default=os.environ.get("SUNNY_IMAGE_PROVIDER", "mock"))
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--only-failed", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--subject-id")
    parser.add_argument("--reference-set-id")
    parser.add_argument("--consent-id")
    parser.add_argument("--allow-hair-change", action="store_true")
    args = parser.parse_args()
    try:
        result = run_pipeline(args.script, args.output_dir, select_provider(args.provider),
                              args.only_failed, args.dry_run, subject_id=args.subject_id,
                              reference_set_id=args.reference_set_id, consent_id=args.consent_id,
                              allow_hair_change=args.allow_hair_change)
    except (OSError, ValueError) as error:
        print(f"오류: {error}", file=sys.stderr)
        return 1
    if args.dry_run:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    for row in result["scenes"]:
        if row["status"] == "failed":
            print(f"장면 {row['scene_id']} 실패 [{row['error']['code']}]: {row['error']['reason']}", file=sys.stderr)
    print(json.dumps({key: result[key] for key in ("status", "provider", "generated_count", "reused_count",
                                                   "failed_scene_ids", "generated_script", "report_path")},
                     ensure_ascii=False, indent=2))
    return 0 if result["status"] == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
