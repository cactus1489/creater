"""Validation for opt-in versioned user review records; legacy sets stay readable."""

from datetime import datetime, timezone
import re


STATUSES = {"unreviewed", "approved", "excluded"}


def validate_review_fields(record: dict) -> None:
    fields = {"review_schema_version", "version", "reviews"}
    if not fields.intersection(record):
        return
    if (record.get("review_schema_version") != 1 or type(record.get("version")) is not int
            or record["version"] < 1 or not isinstance(record.get("parent_reference_set_id"), str)
            or re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", record["parent_reference_set_id"]) is None
            or not isinstance(record.get("reviews"), dict)
            or set(record["reviews"]) != set(record["candidate_image_ids"])):
        raise ValueError("INVALID_REFERENCE_REVIEW_SCHEMA")
    for review in record["reviews"].values():
        if not isinstance(review, dict) or not isinstance(review.get("status"), str) or review["status"] not in STATUSES:
            raise ValueError("INVALID_REVIEW_STATUS")
        if review["status"] == "unreviewed":
            if review.get("reviewed_at") is not None or review.get("confirmation") is not None:
                raise ValueError("INVALID_UNREVIEWED_RECORD")
        else:
            if review.get("confirmation") != "user_confirmed" or not isinstance(review.get("reviewed_at"), str):
                raise ValueError("USER_REVIEW_CONFIRMATION_REQUIRED")
            try:
                moment = datetime.fromisoformat(review["reviewed_at"].replace("Z", "+00:00"))
            except ValueError:
                raise ValueError("INVALID_REVIEW_TIMESTAMP") from None
            if moment.tzinfo is None or moment > datetime.now(timezone.utc):
                raise ValueError("INVALID_REVIEW_TIMESTAMP")
    if any(record["reviews"][image_id]["status"] != "approved" for image_id in record["selected_image_ids"]):
        raise ValueError("ONLY_APPROVED_IMAGES_CAN_BE_SELECTED")
