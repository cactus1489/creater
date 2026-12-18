"""Read-only photo metadata and immutable user-directed reference review versions."""

import copy
from datetime import datetime, timezone
from pathlib import Path
import struct

from app.identity.review_schema import STATUSES, validate_review_fields
from app.identity.store import ROLES, SubjectStore, _asset_path, _digest, _write, identifier


def _dimensions(path: Path) -> tuple[int | None, int | None]:
    """Stored pixel dimensions only; no EXIF values or orientation inference."""
    try:
        with path.open("rb") as stream:
            header = stream.read(29)
            if header[:16] == b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" and len(header) == 29:
                width, height = struct.unpack(">II", header[16:24])
                return (width, height) if width and height else (None, None)
            stream.seek(0)
            if stream.read(2) != b"\xff\xd8":
                return None, None
            for _ in range(4096):
                if stream.read(1) != b"\xff":
                    return None, None
                marker = stream.read(1)
                while marker == b"\xff":
                    marker = stream.read(1)
                if not marker or marker in (b"\xda", b"\xd9"):
                    return None, None
                if marker == b"\x01" or 0xD0 <= marker[0] <= 0xD7:
                    continue
                length = struct.unpack(">H", stream.read(2))[0]
                if length < 2:
                    return None, None
                if marker[0] in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    if length < 8:
                        return None, None
                    _, height, width = struct.unpack(">BHH", stream.read(5))
                    return (width, height) if width and height else (None, None)
                stream.seek(length - 2, 1)
    except (OSError, struct.error):
        pass
    return None, None


def _unreviewed() -> dict:
    return {"status": "unreviewed", "reviewed_at": None, "confirmation": None}


class ReferenceReviewManager:
    def __init__(self, store: SubjectStore | None = None):
        self.store = store if store is not None else SubjectStore()

    def list_images(self, subject_id: str, reference_set_id: str) -> dict:
        references = self.store.load_reference_set(subject_id, reference_set_id)
        checks = self.store.verify_integrity(subject_id)
        statuses = {item["image_id"]: item["status"] for item in checks["images"]}
        result = {"subject_id": subject_id, "reference_set_id": reference_set_id,
                  "integrity_valid": checks["valid"], "real_photos": [], "ai_generated": []}
        for image in self.store.load_catalog(subject_id)["images"]:
            path = _asset_path(image["path"])
            image_id = image["image_id"]
            exists = path.is_file()
            width, height = _dimensions(path) if exists else (None, None)
            actual = _digest(path) if exists else None
            kind = image["classification"]
            review = references.get("reviews", {}).get(image_id, _unreviewed())
            row = {"image_id": image_id, "classification": kind,
                   "width": width, "height": height, "resolution_basis": "stored_pixels_no_exif_rotation",
                   "metadata_status": "ok" if width and height else "unknown_or_unreadable",
                   "size_bytes": path.stat().st_size if exists else None,
                   "sha256": image["sha256"], "current_sha256": actual, "integrity": statuses[image_id],
                   "review_status": review["status"] if kind == "real_photo" else "excluded",
                   "role": references["roles"].get(image_id),
                   "selected_order": references["selected_image_ids"].index(image_id) + 1
                       if image_id in references["selected_image_ids"] else None}
            result["real_photos" if kind == "real_photo" else "ai_generated"].append(row)
        return result

    def save_set(self, subject_id: str, base_set_id: str, new_set_id: str, *,
                 role_updates: dict | None = None, review_updates: dict | None = None,
                 selected_image_ids: list[str] | None = None, user_confirmed: bool = False) -> dict:
        identifier(new_set_id)
        destination = _asset_path(self.store._folder(subject_id) / "reference_sets" / f"{new_set_id}.json")
        if new_set_id == base_set_id or destination.exists():
            raise ValueError("NEW_REFERENCE_SET_ID_REQUIRED")
        base = self.store.load_reference_set(subject_id, base_set_id)
        if not self.store.verify_integrity(subject_id)["valid"]:
            raise ValueError("SOURCE_INTEGRITY_FAILED")
        record = copy.deepcopy(base)
        candidates = record["candidate_image_ids"]
        role_updates = {} if role_updates is None else role_updates
        review_updates = {} if review_updates is None else review_updates
        if not isinstance(role_updates, dict) or not isinstance(review_updates, dict) or type(user_confirmed) is not bool:
            raise ValueError("INVALID_REVIEW_UPDATES")
        if not set(role_updates).issubset(candidates) or not set(review_updates).issubset(candidates):
            raise ValueError("ONLY_REAL_PHOTOS_CAN_BE_REVIEWED_OR_ASSIGNED")
        if review_updates and not user_confirmed:
            raise ValueError("EXPLICIT_USER_REVIEW_CONFIRMATION_REQUIRED")
        record["reviews"] = record.get("reviews", {image_id: _unreviewed() for image_id in candidates})
        for image_id, role in role_updates.items():
            if not isinstance(role, str) or role not in ROLES:
                raise ValueError("INVALID_REFERENCE_ROLE")
            record["roles"][image_id] = role
        for image_id, status in review_updates.items():
            if not isinstance(status, str) or status not in STATUSES:
                raise ValueError("INVALID_REVIEW_STATUS")
            record["reviews"][image_id] = _unreviewed() if status == "unreviewed" else {
                "status": status, "reviewed_at": datetime.now(timezone.utc).isoformat(), "confirmation": "user_confirmed"}
        if selected_image_ids is None:
            selected_image_ids = [image_id for image_id in record["selected_image_ids"]
                                  if record["reviews"][image_id]["status"] == "approved"]
        if (not isinstance(selected_image_ids, list) or any(not isinstance(value, str) for value in selected_image_ids)
                or len(set(selected_image_ids)) != len(selected_image_ids)
                or not set(selected_image_ids).issubset(candidates)):
            raise ValueError("INVALID_REFERENCE_SELECTION")
        if any(record["roles"][image_id] is None for image_id in selected_image_ids):
            raise ValueError("SELECTED_IMAGES_REQUIRE_ROLE")
        record.update(review_schema_version=1, version=base.get("version", 0) + 1,
                      reference_set_id=new_set_id, parent_reference_set_id=base_set_id,
                      selected_image_ids=list(selected_image_ids))
        validate_review_fields(record)
        _write(destination, record)
        return self.store.load_reference_set(subject_id, new_set_id)
