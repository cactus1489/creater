"""Immutable subject records; source photographs are only opened for reading."""

import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
import os


PROJECT_ROOT = Path(__file__).resolve().parents[2]
ASSETS_ROOT = PROJECT_ROOT / "assets"
SUBJECTS_ROOT = ASSETS_ROOT / "subjects"
ROLES = {"front", "left_45", "right_45", "profile_left", "profile_right", "upper_body", "full_body", "expression", "other"}
PRESERVE = ["face_shape", "eyes", "eyebrows", "nose", "mouth", "skin_tone", "body_proportions"]
CHANGEABLE = ["clothing", "background", "location", "pose"]


def identifier(value: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", value) is None:
        raise ValueError("INVALID_IDENTIFIER")
    return value


def _asset_path(value: str | Path) -> Path:
    path = Path(value)
    path = (path if path.is_absolute() else PROJECT_ROOT / path).resolve()
    if not path.is_relative_to(ASSETS_ROOT.resolve()) or path == ASSETS_ROOT.resolve():
        raise ValueError("PRIVATE_ASSET_PATH_REQUIRED")
    return path


def _json(value: dict) -> bytes:
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def assert_git_private(paths: list[Path]) -> None:
    """Check both index and ignore rules; never stage or modify the index."""
    relative = [path.relative_to(PROJECT_ROOT).as_posix() for path in paths]
    # These Git commands only read. Let the OS inherit its environment without
    # copying every variable (including credentials) into a Python dictionary.
    tracked = subprocess.run(["git", "ls-files", "-z", "--", *relative], cwd=PROJECT_ROOT,
                             capture_output=True)
    if tracked.returncode != 0:
        raise ValueError("GIT_PRIVACY_CHECK_FAILED")
    if tracked.stdout:
        raise ValueError("PRIVATE_ASSET_IS_GIT_TRACKED")
    ignored = subprocess.run(["git", "check-ignore", "--no-index", "-z", "--stdin"],
                             input=("\0".join(relative) + "\0").encode("utf-8"),
                             cwd=PROJECT_ROOT, capture_output=True)
    if ignored.returncode not in (0, 1):
        raise ValueError("GIT_PRIVACY_CHECK_FAILED")
    entries = {name.decode("utf-8") for name in ignored.stdout.split(b"\0") if name}
    if not set(relative).issubset(entries):
        raise ValueError("PRIVATE_ASSET_NOT_IGNORED")


def _read(path: Path) -> dict:
    path = _asset_path(path)
    assert_git_private([path])
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError("PRIVATE_RECORD_MISSING_OR_INVALID") from None
    if not isinstance(result, dict) or result.get("schema_version") != 1:
        raise ValueError("PRIVATE_RECORD_SCHEMA_INVALID")
    return result


def _write(path: Path, value: dict) -> None:
    path = _asset_path(path)
    assert_git_private([path])
    raw = _json(value)
    if path.exists():
        if path.read_bytes() != raw:
            raise ValueError("IMMUTABLE_RECORD_EXISTS_USE_NEW_ID")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".identity-", dir=path.parent) as directory:
        temporary = Path(directory) / "record.json"
        temporary.write_bytes(raw)
        os.link(temporary, path)


def _scope(values: list[str] | None) -> list[str]:
    if values is None:
        return []
    if (not isinstance(values, list) or any(not isinstance(value, str) for value in values)
            or len(set(values)) != len(values)):
        raise ValueError("INVALID_CONSENT_SCOPE")
    return [identifier(value) for value in values]


def validate_approval(approved, services, purposes, approved_at) -> None:
    if type(approved) is not bool:
        raise ValueError("INVALID_APPROVAL_FLAG")
    _scope(services)
    _scope(purposes)
    if not approved:
        if services or purposes or approved_at is not None:
            raise ValueError("UNAPPROVED_CONSENT_MUST_HAVE_EMPTY_SCOPE")
        return
    if not services or not purposes or not isinstance(approved_at, str):
        raise ValueError("APPROVAL_REQUIRES_SCOPES_AND_TIMESTAMP")
    try:
        moment = datetime.fromisoformat(approved_at.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("INVALID_APPROVAL_TIMESTAMP") from None
    if moment.tzinfo is None or moment > datetime.now(timezone.utc):
        raise ValueError("INVALID_APPROVAL_TIMESTAMP")


class SubjectStore:
    def __init__(self, root: Path = SUBJECTS_ROOT):
        self.root = _asset_path(root)
        if self.root.is_relative_to((ASSETS_ROOT / "face/original").resolve()):
            raise ValueError("METADATA_CANNOT_BE_STORED_WITH_ORIGINALS")

    def _folder(self, subject_id: str) -> Path:
        return _asset_path(self.root / identifier(subject_id))

    def register(self, subject_id: str, manifest: dict, reference_set_id: str = "identity_v001") -> dict:
        folder = self._folder(subject_id)
        identifier(reference_set_id)
        if not isinstance(manifest, dict) or manifest.get("classification_basis") != "user_confirmed":
            raise ValueError("USER_CONFIRMED_CLASSIFICATION_REQUIRED")
        source_dir = _asset_path(manifest["source_directory"])
        records = manifest.get("files")
        if not isinstance(records, list) or not records:
            raise ValueError("EMPTY_REGISTRATION_MANIFEST")
        images, declared, ids = [], set(), set()
        for record in records:
            image_id = identifier(record["image_id"])
            kind = record.get("classification")
            if kind not in ("real_photo", "ai_generated") or image_id in ids:
                raise ValueError("INVALID_IMAGE_CLASSIFICATION_OR_ID")
            path = _asset_path(record["path"])
            if path.parent != source_dir or path.suffix.lower() not in {".jpg", ".jpeg", ".png", ".webp"}:
                raise ValueError("INVALID_REGISTERED_IMAGE_PATH")
            expected = record.get("sha256")
            if not isinstance(expected, str) or re.fullmatch("[0-9a-f]{64}", expected) is None:
                raise ValueError("INVALID_SOURCE_SHA256")
            if not path.is_file() or _digest(path) != expected:
                raise ValueError(f"SOURCE_INTEGRITY_FAILED:{image_id}")
            if path in declared:
                raise ValueError("DUPLICATE_SOURCE_FILE")
            images.append({"image_id": image_id, "path": path.relative_to(PROJECT_ROOT).as_posix(),
                           "classification": kind, "sha256": expected,
                           "identity_reference_eligible": kind == "real_photo"})
            declared.add(path)
            ids.add(image_id)
        observed = {path.resolve() for path in source_dir.iterdir() if path.is_file()}
        if observed != declared:
            raise ValueError("UNCLASSIFIED_FILES_REQUIRE_USER_CONFIRMATION")
        assert_git_private(list(declared))
        candidates = [image["image_id"] for image in images if image["identity_reference_eligible"]]
        catalog = {"schema_version": 1, "subject_id": subject_id,
                   "classification_basis": "user_confirmed", "images": images}
        catalog_hash = hashlib.sha256(_json(catalog)).hexdigest()
        profile = {"schema_version": 1, "subject_id": subject_id, "catalog_sha256": catalog_hash,
                   "preserve_features": list(PRESERVE), "changeable_elements": list(CHANGEABLE),
                   "default_allow_hair_change": False, "default_reference_set_id": reference_set_id}
        references = {"schema_version": 1, "subject_id": subject_id, "reference_set_id": reference_set_id,
                      "catalog_sha256": catalog_hash, "candidate_image_ids": candidates,
                      "selected_image_ids": [], "roles": {image_id: None for image_id in candidates}}
        _write(folder / "catalog.json", catalog)
        _write(folder / "reference_sets" / f"{reference_set_id}.json", references)
        _write(folder / "profile.json", profile)
        return {"subject_id": subject_id, "real_photo_count": len(candidates),
                "ai_generated_count": len(images) - len(candidates), "reference_set_id": reference_set_id}

    def load_profile(self, subject_id: str) -> dict:
        profile = _read(self._folder(subject_id) / "profile.json")
        if profile.get("subject_id") != subject_id or profile.get("default_allow_hair_change") is not False:
            raise ValueError("INVALID_SUBJECT_PROFILE")
        return profile

    def load_catalog(self, subject_id: str) -> dict:
        folder = self._folder(subject_id)
        profile = self.load_profile(subject_id)
        path = folder / "catalog.json"
        catalog = _read(path)
        if _digest(path) != profile["catalog_sha256"] or catalog.get("subject_id") != subject_id:
            raise ValueError("CATALOG_INTEGRITY_FAILED")
        return catalog

    def load_reference_set(self, subject_id: str, reference_set_id: str) -> dict:
        references = _read(self._folder(subject_id) / "reference_sets" / f"{identifier(reference_set_id)}.json")
        catalog = self.load_catalog(subject_id)
        eligible = [item["image_id"] for item in catalog["images"] if item["classification"] == "real_photo"]
        if (references.get("subject_id") != subject_id or references.get("reference_set_id") != reference_set_id
                or references.get("catalog_sha256") != self.load_profile(subject_id)["catalog_sha256"]
                or references.get("candidate_image_ids") != eligible
                or not isinstance(references.get("roles"), dict) or set(references["roles"]) != set(eligible)):
            raise ValueError("INVALID_REFERENCE_SET")
        selected = references.get("selected_image_ids")
        if (not isinstance(selected, list) or any(not isinstance(item, str) for item in selected)
                or len(set(selected)) != len(selected)
                or not set(selected).issubset(eligible)
                or any(role is not None and (not isinstance(role, str) or role not in ROLES)
                       for role in references["roles"].values())
                or any(references["roles"][image_id] is None for image_id in selected)):
            raise ValueError("INVALID_REFERENCE_SELECTION")
        from app.identity.review_schema import validate_review_fields
        validate_review_fields(references)
        return references

    def assign_role(self, subject_id: str, base_set_id: str, new_set_id: str, image_id: str, role: str) -> dict:
        if role not in ROLES or new_set_id == base_set_id:
            raise ValueError("NEW_REFERENCE_SET_AND_VALID_ROLE_REQUIRED")
        references = copy.deepcopy(self.load_reference_set(subject_id, base_set_id))
        if "review_schema_version" in references:
            raise ValueError("USE_SAVE_SET_FOR_REVIEW_MANAGED_REFERENCES")
        if image_id not in references["candidate_image_ids"]:
            raise ValueError("ONLY_REAL_PHOTOS_CAN_BE_IDENTITY_REFERENCES")
        references.update(reference_set_id=identifier(new_set_id), parent_reference_set_id=base_set_id)
        references["roles"][image_id] = role
        if image_id not in references["selected_image_ids"]:
            references["selected_image_ids"].append(image_id)
        _write(self._folder(subject_id) / "reference_sets" / f"{new_set_id}.json", references)
        return references

    def verify_integrity(self, subject_id: str) -> dict:
        catalog = self.load_catalog(subject_id)
        paths = [_asset_path(image["path"]) for image in catalog["images"]]
        assert_git_private(paths)
        checks = []
        for image, path in zip(catalog["images"], paths):
            status = "missing" if not path.is_file() else "ok" if _digest(path) == image["sha256"] else "sha256_mismatch"
            checks.append({"image_id": image["image_id"], "status": status})
        return {"subject_id": subject_id, "valid": all(item["status"] == "ok" for item in checks), "images": checks}

    def create_consent(self, subject_id: str, consent_id: str, *, approved: bool = False,
                       services: list[str] | None = None, purposes: list[str] | None = None,
                       approved_at: str | None = None) -> dict:
        self.load_profile(subject_id)
        services, purposes = _scope(services), _scope(purposes)
        validate_approval(approved, services, purposes, approved_at)
        consent = {"schema_version": 1, "subject_id": subject_id, "consent_id": identifier(consent_id),
                   "approved": approved, "allowed_services": services, "allowed_purposes": purposes,
                   "approved_at": approved_at, "revoked": False}
        _write(self._folder(subject_id) / "consents" / f"{consent_id}.json", consent)
        return consent

    def load_consent(self, subject_id: str, consent_id: str) -> dict:
        folder = self._folder(subject_id)
        consent = _read(folder / "consents" / f"{identifier(consent_id)}.json")
        if consent.get("subject_id") != subject_id or consent.get("consent_id") != consent_id:
            raise ValueError("CONSENT_SUBJECT_MISMATCH")
        validate_approval(consent.get("approved"), consent.get("allowed_services"),
                          consent.get("allowed_purposes"), consent.get("approved_at"))
        if consent.get("revoked") is not False:
            raise ValueError("INVALID_CONSENT_RECORD")
        revocation_path = folder / "revocations" / f"{consent_id}.json"
        if revocation_path.exists():
            revocation = _read(revocation_path)
            if revocation.get("subject_id") != subject_id or revocation.get("consent_id") != consent_id:
                raise ValueError("INVALID_REVOCATION_RECORD")
            consent.update(revoked=True, revoked_at=revocation["revoked_at"])
        return consent

    def revoke_consent(self, subject_id: str, consent_id: str) -> dict:
        consent = self.load_consent(subject_id, consent_id)
        if not consent["revoked"]:
            _write(self._folder(subject_id) / "revocations" / f"{consent_id}.json",
                   {"schema_version": 1, "subject_id": subject_id, "consent_id": consent_id,
                    "revoked_at": datetime.now(timezone.utc).isoformat()})
        return self.load_consent(subject_id, consent_id)
