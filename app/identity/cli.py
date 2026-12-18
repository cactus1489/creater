"""Local identity metadata CLI. Emits IDs/counts only, never source paths/photos."""

import argparse
import json
import sys

from app.identity.store import SubjectStore, _asset_path
from app.identity.review import ReferenceReviewManager


def _updates(values: list[str] | None) -> dict:
    result = {}
    for value in values or []:
        image_id, separator, setting = value.partition("=")
        if not separator or not image_id or not setting or image_id in result:
            raise ValueError("EXPECTED_UNIQUE_IMAGE_ID_EQUALS_VALUE")
        result[image_id] = setting
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="원본을 보존하는 로컬 인물·참조·동의 관리")
    commands = parser.add_subparsers(dest="command", required=True)
    register = commands.add_parser("register")
    register.add_argument("--subject-id", required=True)
    register.add_argument("--manifest", required=True)
    register.add_argument("--reference-set-id", default="identity_v001")
    verify = commands.add_parser("verify")
    verify.add_argument("--subject-id", required=True)
    role = commands.add_parser("set-role")
    role.add_argument("--subject-id", required=True)
    role.add_argument("--base-set", required=True)
    role.add_argument("--new-set", required=True)
    role.add_argument("--image-id", required=True)
    role.add_argument("--role", required=True)
    consent = commands.add_parser("consent")
    consent.add_argument("--subject-id", required=True)
    consent.add_argument("--consent-id", required=True)
    consent.add_argument("--approve", action="store_true")
    consent.add_argument("--service", action="append")
    consent.add_argument("--purpose", action="append")
    consent.add_argument("--approved-at")
    revoke = commands.add_parser("revoke")
    revoke.add_argument("--subject-id", required=True)
    revoke.add_argument("--consent-id", required=True)
    for command in ("list-images", "show-set"):
        query = commands.add_parser(command)
        query.add_argument("--subject-id", required=True)
        query.add_argument("--reference-set-id", required=True)
    save = commands.add_parser("save-set")
    save.add_argument("--subject-id", required=True)
    save.add_argument("--base-set", required=True)
    save.add_argument("--new-set", required=True)
    save.add_argument("--role", action="append")
    save.add_argument("--review", action="append")
    save.add_argument("--user-confirmed", action="store_true")
    selection = save.add_mutually_exclusive_group()
    selection.add_argument("--select", action="append")
    selection.add_argument("--clear-selection", action="store_true")
    args = parser.parse_args()
    store = SubjectStore()
    try:
        if args.command == "list-images":
            result = ReferenceReviewManager(store).list_images(args.subject_id, args.reference_set_id)
        elif args.command == "show-set":
            result = store.load_reference_set(args.subject_id, args.reference_set_id)
        elif args.command == "save-set":
            result = ReferenceReviewManager(store).save_set(args.subject_id, args.base_set, args.new_set,
                role_updates=_updates(args.role), review_updates=_updates(args.review),
                selected_image_ids=[] if args.clear_selection else args.select, user_confirmed=args.user_confirmed)
        elif args.command == "register":
            manifest = json.loads(_asset_path(args.manifest).read_text(encoding="utf-8"))
            result = store.register(args.subject_id, manifest, args.reference_set_id)
        elif args.command == "verify":
            checked = store.verify_integrity(args.subject_id)
            result = {"subject_id": args.subject_id, "valid": checked["valid"],
                      "checked_count": len(checked["images"]),
                      "failed_image_ids": [item["image_id"] for item in checked["images"] if item["status"] != "ok"]}
        elif args.command == "set-role":
            record = store.assign_role(args.subject_id, args.base_set, args.new_set, args.image_id, args.role)
            result = {"subject_id": args.subject_id, "reference_set_id": record["reference_set_id"],
                      "selected_count": len(record["selected_image_ids"])}
        else:
            if args.command == "consent":
                record = store.create_consent(args.subject_id, args.consent_id, approved=args.approve,
                                               services=args.service, purposes=args.purpose, approved_at=args.approved_at)
            else:
                record = store.revoke_consent(args.subject_id, args.consent_id)
            result = {"subject_id": args.subject_id, "consent_id": args.consent_id,
                      "approved": record["approved"], "revoked": record["revoked"],
                      "external_execution_enabled": False}
    except (OSError, ValueError, KeyError) as error:
        # File-system exception strings can contain private filenames: do not log them.
        code = str(error) if isinstance(error, ValueError) else type(error).__name__
        print(f"오류: {code}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result.get("valid") is False else 0


if __name__ == "__main__":
    raise SystemExit(main())
