"""Fail-closed metadata authorization; no network or image transmission code."""

import hashlib
import json

from app.identity.store import SubjectStore
from app.image_generator.base import ImageRequest


def _fingerprint(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def authorize_transfer(store: SubjectStore, subject_id: str, reference_set_id: str,
                       consent_id: str | None, service: str, purpose: str) -> dict:
    """Check consent scope and selected real photos; this does not send anything."""
    if not subject_id or not reference_set_id or not consent_id:
        raise PermissionError("CONSENT_REQUIRED")
    try:
        consent = store.load_consent(subject_id, consent_id)
        if (consent["approved"] is not True or consent["revoked"] is not False
                or service not in consent["allowed_services"] or purpose not in consent["allowed_purposes"]):
            raise PermissionError("CONSENT_NOT_APPROVED_REVOKED_OR_SCOPE_MISMATCH")
        references = store.load_reference_set(subject_id, reference_set_id)
        if not references["selected_image_ids"]:
            raise PermissionError("REFERENCE_SELECTION_REQUIRED")
        if not store.verify_integrity(subject_id)["valid"]:
            raise PermissionError("SOURCE_INTEGRITY_FAILED")
    except ValueError:
        raise PermissionError("INVALID_CONSENT_OR_REFERENCE_RECORD") from None
    return {"subject_id": subject_id, "reference_set_id": reference_set_id, "consent_id": consent_id,
            "selected_image_ids": list(references["selected_image_ids"])}


def guard_image_request(request: ImageRequest, store: SubjectStore | None = None,
                        *, uses_network: bool = False, service: str | None = None,
                        purpose: str = "reference_image_generation") -> dict | None:
    if type(request.allow_hair_change) is not bool or type(uses_network) is not bool:
        raise ValueError("BOOLEAN_JOB_FLAGS_REQUIRED")
    store = store if store is not None else SubjectStore()
    if uses_network:
        authorize_transfer(store, request.subject_id, request.reference_set_id, request.consent_id, service, purpose)
        # Consent alone is never permission to enable a paid/network adapter.
        raise PermissionError("EXTERNAL_PROVIDER_EXECUTION_DISABLED")
    if request.subject_id is None and request.reference_set_id is None and request.consent_id is None:
        if request.allow_hair_change:
            raise ValueError("SUBJECT_REQUIRED_FOR_HAIR_CHANGE_SETTING")
        return None
    if not request.subject_id or not request.reference_set_id:
        raise ValueError("SUBJECT_AND_REFERENCE_SET_REQUIRED_TOGETHER")
    references = store.load_reference_set(request.subject_id, request.reference_set_id)
    profile = store.load_profile(request.subject_id)
    if not store.verify_integrity(request.subject_id)["valid"]:
        raise ValueError("SOURCE_INTEGRITY_FAILED")
    consent = store.load_consent(request.subject_id, request.consent_id) if request.consent_id else None
    return {"subject_id": request.subject_id, "reference_set_id": request.reference_set_id,
            "consent_id": request.consent_id, "allow_hair_change": request.allow_hair_change,
            "profile_sha256": _fingerprint(profile), "reference_set_sha256": _fingerprint(references),
            "consent_state_sha256": _fingerprint(consent) if consent is not None else None,
            "external_execution_enabled": False}
