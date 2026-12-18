"""Offline request assembly only. No provider dispatch, credentials or transport."""

import argparse
from dataclasses import asdict, dataclass, fields, replace
import hashlib
import json
import os
from pathlib import Path
import tempfile

from app.editor.script_reel import load_script
from app.identity.reference_resolver import ReferenceBinding, resolve_references, validate_reference_request
from app.identity.store import PRESERVE, SubjectStore, identifier
from app.image_generator.base import ImageRequest, SceneChanges
from app.image_generator.gemini_costs import DIMENSIONS, validate_request
from app.image_generator.reference_prompt import build_reference_prompt
from app.planner.reel_plan import JOBS_ROOT, validate_plan


def _hash(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class OfflineRequestJob:
    provider: str
    requests: tuple[ImageRequest, ...]
    references: tuple[ReferenceBinding, ...]
    source_plan_sha256: str
    profile_sha256: str
    reference_set_sha256: str
    consent_state_sha256: str

    def to_dict(self) -> dict:
        return {"schema_version": 1, "mode": "offline_reference_requests", "provider": self.provider,
                "external_api_used": False, "external_execution_enabled": False, "transfer_authorized": False,
                "images_generated": 0, "reference_payload_loaded": False, "api_key_accessed": False,
                "source_plan_sha256": self.source_plan_sha256, "profile_sha256": self.profile_sha256,
                "reference_set_sha256": self.reference_set_sha256, "consent_state_sha256": self.consent_state_sha256,
                "references": [asdict(item) for item in self.references],
                "requests": [asdict(request) for request in self.requests]}


def assemble_job(plan: dict, subject_id: str, reference_set_id: str, consent_id: str, *,
                 edits: dict[int, SceneChanges] | None = None, provider: str = "gemini",
                 model: str = "gemini-3.1-flash-image", resolution: str = "1K",
                 allow_hair_change: bool = False, store: SubjectStore | None = None) -> OfflineRequestJob:
    validate_plan(plan)
    if provider not in ("gemini", "mock") or resolution not in DIMENSIONS or type(allow_hair_change) is not bool:
        raise ValueError("INVALID_OFFLINE_PROVIDER_RESOLUTION_OR_HAIR_FLAG")
    for value in (subject_id, reference_set_id, consent_id):
        identifier(value)
    store = store if store is not None else SubjectStore()
    references = resolve_references(store, subject_id, reference_set_id)
    profile = store.load_profile(subject_id)
    refset = store.load_reference_set(subject_id, reference_set_id)
    # Read state/ownership only. Offline assembly never grants transmission consent.
    consent = store.load_consent(subject_id, consent_id)
    features = profile.get("preserve_features")
    if not isinstance(features, list) or any(not isinstance(value, str) or not value for value in features):
        raise ValueError("INVALID_PRESERVED_FEATURES")
    preserved = tuple(dict.fromkeys([*PRESERVE, *features]))
    edits = {} if edits is None else edits
    scene_ids = {scene["id"] for scene in plan["scenes"]}
    if (not isinstance(edits, dict) or any(type(key) is not int or key not in scene_ids for key in edits)
            or any(not isinstance(value, SceneChanges) for value in edits.values())):
        raise ValueError("INVALID_SCENE_EDITS")
    requests = []
    width, height = DIMENSIONS[resolution]
    for scene in plan["scenes"]:
        changes = edits.get(scene["id"], SceneChanges())
        for value in asdict(changes).values():
            if value is not None and (not isinstance(value, str) or not value.strip() or len(value) > 1000):
                raise ValueError("INVALID_SCENE_CHANGE_VALUE")
        if changes.hairstyle is not None and not allow_hair_change:
            raise ValueError("HAIR_CHANGE_NOT_ALLOWED")
        if changes.action is None:
            changes = replace(changes, action=scene["video_description"])
        prompt, negative = build_reference_prompt(scene, references, preserved, changes, allow_hair_change,
                                                   model, resolution, width, height)
        request = ImageRequest(scene["id"], prompt, negative, width, height,
            subject_id, reference_set_id, consent_id, allow_hair_change,
            tuple(ref.image_id for ref in references), model, resolution,
            tuple((ref.image_id, ref.role) for ref in references), preserved, changes, "9:16")
        validate_request(request)
        # Revalidate each assembled request against selected IDs, roles, review and original hashes.
        validate_reference_request(request, store)
        requests.append(request)
    return OfflineRequestJob(provider, tuple(requests), references, _hash(plan), _hash(profile), _hash(refset), _hash(consent))


def write_report(report: dict, output: Path) -> None:
    output = output.resolve()
    if not output.is_relative_to(JOBS_ROOT.resolve()) or output.suffix.lower() != ".json":
        raise ValueError("OFFLINE_REPORT_REQUIRES_NEW_JOBS_JSON")
    if output.exists():
        raise FileExistsError("OFFLINE_REPORT_EXISTS")
    raw = (json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".offline-requests-", dir=output.parent) as directory:
        temporary = Path(directory) / "report.json"
        temporary.write_bytes(raw)
        os.link(temporary, output)


def main() -> int:
    parser = argparse.ArgumentParser(description="검수된 실제 인물 참조로 오프라인 요청만 조립합니다. 이미지 생성 없음.")
    parser.add_argument("--script", type=Path, required=True)
    parser.add_argument("--subject-id", required=True)
    parser.add_argument("--reference-set-id", required=True)
    parser.add_argument("--consent-id", required=True)
    parser.add_argument("--provider", choices=("gemini", "mock"), default="gemini")
    parser.add_argument("--model", default="gemini-3.1-flash-image")
    parser.add_argument("--resolution", choices=DIMENSIONS, default="1K")
    parser.add_argument("--allow-hair-change", action="store_true")
    parser.add_argument("--changes", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        plan, _ = load_script(args.script)
        edits = None
        if args.changes is not None:
            path = args.changes.resolve()
            if not path.is_relative_to(JOBS_ROOT.resolve()) or path.suffix.lower() != ".json":
                raise ValueError("CHANGES_REQUIRES_JOBS_JSON")
            document = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(document, dict) or document.get("schema_version") != 1 or not isinstance(document.get("scenes"), dict):
                raise ValueError("INVALID_CHANGES_SCHEMA")
            edits = {}
            allowed = {field.name for field in fields(SceneChanges)}
            for scene_id, values in document["scenes"].items():
                if not scene_id.isdecimal() or str(int(scene_id)) != scene_id or not isinstance(values, dict) or not set(values).issubset(allowed):
                    raise ValueError("INVALID_CHANGES_SCENE_OR_FIELDS")
                edits[int(scene_id)] = SceneChanges(**values)
        job = assemble_job(plan, args.subject_id, args.reference_set_id, args.consent_id, edits=edits,
                           provider=args.provider, model=args.model, resolution=args.resolution,
                           allow_hair_change=args.allow_hair_change, store=SubjectStore())
        report = job.to_dict()
        if args.output is not None:
            write_report(report, args.output)
            print(json.dumps({"mode": report["mode"], "request_count": len(job.requests), "reference_count": len(job.references),
                              "images_generated": 0, "external_api_used": False}, ensure_ascii=False))
        else:
            print(json.dumps(report, ensure_ascii=False, indent=2))
    except (OSError, ValueError, KeyError, TypeError):
        print("오프라인 요청 조립 실패: 참조 승인·역할·SHA256·장면 변경값·출력 경로를 확인하세요.")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
