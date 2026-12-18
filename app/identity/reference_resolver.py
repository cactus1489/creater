"""Bind approved real-photo IDs to verified metadata, without loading image payloads."""

from dataclasses import dataclass

from app.identity.store import SubjectStore, _asset_path, _digest, assert_git_private
from app.image_generator.base import ImageRequest


@dataclass(frozen=True)
class ReferenceBinding:
    image_id: str
    role: str
    sha256: str


def resolve_references(store: SubjectStore, subject_id: str, reference_set_id: str,
                       expected_roles: tuple[tuple[str, str], ...] | None = None) -> tuple[ReferenceBinding, ...]:
    references = store.load_reference_set(subject_id, reference_set_id)
    selected = references["selected_image_ids"]
    if references.get("review_schema_version") != 1 or not selected:
        raise ValueError("APPROVED_REVIEW_REFERENCES_REQUIRED")
    registered = tuple((image_id, references["roles"][image_id]) for image_id in selected)
    if expected_roles is not None and expected_roles != registered:
        raise ValueError("REFERENCE_SELECTION_ORDER_OR_ROLE_MISMATCH")
    catalog = {image["image_id"]: image for image in store.load_catalog(subject_id)["images"]}
    result = []
    for image_id, role in registered:
        image = catalog[image_id]
        if image["classification"] != "real_photo" or image.get("identity_reference_eligible") is not True:
            raise ValueError("AI_OR_NON_REAL_REFERENCE_FORBIDDEN")
        if references["reviews"][image_id]["status"] != "approved":
            raise ValueError("UNAPPROVED_REFERENCE_FORBIDDEN")
        path = _asset_path(image["path"])
        assert_git_private([path])
        if not path.is_file() or _digest(path) != image["sha256"]:
            raise ValueError(f"SOURCE_INTEGRITY_FAILED:{image_id}")
        result.append(ReferenceBinding(image_id, role, image["sha256"]))
    return tuple(result)


def validate_reference_request(request: ImageRequest, store: SubjectStore) -> bool:
    if not request.reference_image_ids or not request.reference_roles:
        raise ValueError("REFERENCE_IDS_AND_ROLES_REQUIRED")
    references = resolve_references(store, request.subject_id, request.reference_set_id, request.reference_roles)
    if request.reference_image_ids != tuple(item.image_id for item in references):
        raise ValueError("REFERENCE_IDS_ORDER_MISMATCH")
    return True
