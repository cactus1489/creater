"""Identity registration and consent tests use only temporary non-personal fixtures."""

from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from app.identity.store import ASSETS_ROOT, PROJECT_ROOT, SubjectStore
from app.identity.authorization import authorize_transfer, guard_image_request
from app.image_generator.base import ImageRequest
from app.image_generator.mock_provider import MockImageProvider
from app.image_generator.pipeline import run_pipeline
from app.planner.reel_plan import JOBS_ROOT, create_plan, save_plan


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ASSETS_ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.originals = self.root / "originals"
        self.originals.mkdir()
        self.files = []
        for index, kind in enumerate(("real_photo", "real_photo", "ai_generated")):
            path = self.originals / f"fixture_{index}.jpg"
            path.write_bytes(f"non-personal integrity fixture {index}".encode())
            self.files.append({"image_id": f"image_{index}", "path": path.relative_to(PROJECT_ROOT).as_posix(),
                               "classification": kind, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
        self.manifest = {"classification_basis": "user_confirmed",
                         "source_directory": self.originals.relative_to(PROJECT_ROOT).as_posix(),
                         "files": self.files}
        self.store = SubjectStore(self.root / "subjects")
        self.store.register("test_subject", self.manifest, "identity_v001")
        self.request = ImageRequest(1, "mock", "no text", subject_id="test_subject",
                                    reference_set_id="identity_v001", consent_id=None)

    def select_front(self):
        self.store.assign_role("test_subject", "identity_v001", "identity_v002", "image_0", "front")

    def approve(self, consent_id="consent_ok", subject="test_subject", services=None, purposes=None):
        return self.store.create_consent(subject, consent_id, approved=True,
                                         services=services or ["example_service"],
                                         purposes=purposes or ["reference_image_generation"],
                                         approved_at=datetime.now(timezone.utc).isoformat())

    def test_only_real_photos_are_candidates_and_roles_are_unassigned(self):
        references = self.store.load_reference_set("test_subject", "identity_v001")
        self.assertEqual(references["candidate_image_ids"], ["image_0", "image_1"])
        self.assertEqual(references["selected_image_ids"], [])
        self.assertTrue(all(role is None for role in references["roles"].values()))
        catalog = self.store.load_catalog("test_subject")
        self.assertFalse(catalog["images"][2]["identity_reference_eligible"])

    def test_profile_has_preserved_traits_mutable_elements_and_safe_hair_default(self):
        profile = self.store.load_profile("test_subject")
        self.assertIn("face_shape", profile["preserve_features"])
        self.assertEqual(profile["changeable_elements"], ["clothing", "background", "location", "pose"])
        self.assertIs(profile["default_allow_hair_change"], False)

    def test_ai_image_cannot_get_identity_reference_role(self):
        with self.assertRaises(ValueError):
            self.store.assign_role("test_subject", "identity_v001", "bad_set", "image_2", "front")

    def test_role_assignment_creates_new_set_and_preserves_previous(self):
        previous = self.store.load_reference_set("test_subject", "identity_v001")
        self.select_front()
        self.assertEqual(self.store.load_reference_set("test_subject", "identity_v001"), previous)
        self.assertEqual(self.store.load_reference_set("test_subject", "identity_v002")["roles"]["image_0"], "front")

    def test_integrity_detects_modified_and_missing_fixture(self):
        self.assertTrue(self.store.verify_integrity("test_subject")["valid"])
        path = PROJECT_ROOT / self.files[0]["path"]
        path.write_bytes(b"changed fixture")
        self.assertFalse(self.store.verify_integrity("test_subject")["valid"])
        path.unlink()
        self.assertFalse(self.store.verify_integrity("test_subject")["valid"])

    def test_registration_never_changes_original_bytes(self):
        before = {p: p.read_bytes() for p in self.originals.iterdir()}
        self.store.register("another_subject", self.manifest, "identity_v001")
        self.assertEqual({p: p.read_bytes() for p in self.originals.iterdir()}, before)

    def test_unclassified_file_or_wrong_hash_blocks_registration(self):
        unknown = self.originals / "unknown.jpg"
        unknown.write_bytes(b"unknown fixture")
        with self.assertRaises(ValueError):
            self.store.register("unknown_subject", self.manifest, "identity_v001")
        unknown.unlink()
        self.manifest["files"][0]["sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            self.store.register("bad_hash", self.manifest, "identity_v001")

    def test_path_escape_and_unconfirmed_classification_are_rejected(self):
        for subject_id in ("../escape", "bad/id", ""):
            with self.subTest(subject_id=subject_id), self.assertRaises(ValueError):
                self.store.register(subject_id, self.manifest, "identity_v001")
        self.manifest["classification_basis"] = "filename_guess"
        with self.assertRaises(ValueError):
            self.store.register("unconfirmed", self.manifest, "identity_v001")

    def test_consent_defaults_to_unapproved_and_blocks_transfer(self):
        consent = self.store.create_consent("test_subject", "pending")
        self.assertIs(consent["approved"], False)
        self.assertEqual(consent["allowed_services"], [])
        self.assertIsNone(consent["approved_at"])
        self.select_front()
        with self.assertRaises(PermissionError):
            authorize_transfer(self.store, "test_subject", "identity_v002", "pending",
                               "example_service", "reference_image_generation")

    def test_missing_consent_blocks_transfer(self):
        self.select_front()
        with self.assertRaises(PermissionError):
            authorize_transfer(self.store, "test_subject", "identity_v002", None,
                               "example_service", "reference_image_generation")

    def test_consent_scopes_and_revocation_are_checked(self):
        self.select_front()
        self.approve()
        result = authorize_transfer(self.store, "test_subject", "identity_v002", "consent_ok",
                                    "example_service", "reference_image_generation")
        self.assertEqual(result["selected_image_ids"], ["image_0"])
        for service, purpose in (("other_service", "reference_image_generation"), ("example_service", "voice_cloning")):
            with self.subTest(service=service, purpose=purpose), self.assertRaises(PermissionError):
                authorize_transfer(self.store, "test_subject", "identity_v002", "consent_ok", service, purpose)
        self.store.revoke_consent("test_subject", "consent_ok")
        self.assertTrue(self.store.load_consent("test_subject", "consent_ok")["revoked"])
        with self.assertRaises(PermissionError):
            authorize_transfer(self.store, "test_subject", "identity_v002", "consent_ok",
                               "example_service", "reference_image_generation")

    def test_approval_requires_valid_timestamp_and_nonempty_scopes(self):
        for timestamp in (None, "not-a-date", "2026-01-01T00:00:00",
                          (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()):
            with self.subTest(timestamp=timestamp), self.assertRaises(ValueError):
                self.store.create_consent("test_subject", "bad", approved=True, services=["example_service"],
                                          purposes=["reference_image_generation"], approved_at=timestamp)
        with self.assertRaises(ValueError):
            self.store.create_consent("test_subject", "empty", approved=True,
                                      approved_at=datetime.now(timezone.utc).isoformat())

    def test_external_execution_stays_disabled_even_with_approved_consent(self):
        self.select_front()
        self.approve()
        request = ImageRequest(1, "mock", "no text", subject_id="test_subject",
                               reference_set_id="identity_v002", consent_id="consent_ok")
        with self.assertRaises(PermissionError):
            guard_image_request(request, self.store, uses_network=True, service="example_service",
                                purpose="reference_image_generation")

    def test_legacy_request_and_mock_identity_request_are_compatible(self):
        self.assertIsNone(ImageRequest(1, "mock", "no text").subject_id)
        self.assertIsNone(guard_image_request(ImageRequest(1, "mock", "no text"), self.store))
        identity = guard_image_request(self.request, self.store)
        self.assertFalse(identity["allow_hair_change"])
        self.assertNotIn("path", json.dumps(identity))

    def test_partial_identity_or_nonboolean_hair_setting_is_rejected(self):
        with self.assertRaises(ValueError):
            guard_image_request(ImageRequest(1, "mock", "no text", subject_id="test_subject"), self.store)
        with self.assertRaises(ValueError):
            guard_image_request(ImageRequest(1, "mock", "no text", allow_hair_change="yes"), self.store)

    def test_malformed_reference_types_fail_with_safe_validation_error(self):
        path = self.store.root / "test_subject/reference_sets/identity_v001.json"
        original = path.read_text(encoding="utf-8")
        for field, value in (("selected_image_ids", [{}]), ("roles", {"image_0": {}, "image_1": None})):
            record = json.loads(original)
            record[field] = value
            path.write_text(json.dumps(record), encoding="utf-8")
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.store.load_reference_set("test_subject", "identity_v001")

    def test_mock_pipeline_passes_ids_without_photo_data_and_preserves_renderer_contract(self):
        class Capture(MockImageProvider):
            def __init__(self): self.requests = []
            def generate(self, request, output):
                self.requests.append(request)
                return super().generate(request, output)
        with tempfile.TemporaryDirectory(dir=JOBS_ROOT) as directory:
            directory = Path(directory)
            script = directory / "script.json"
            save_plan(create_plan("아침"), script)
            provider = Capture()
            result = run_pipeline(script, directory / "generated", provider,
                                  subject_id="test_subject", reference_set_id="identity_v001",
                                  allow_hair_change=True, identity_store=self.store)
            self.assertEqual(result["status"], "complete")
            self.assertEqual(len(provider.requests), 5)
            self.assertTrue(all(r.subject_id == "test_subject" and r.allow_hair_change for r in provider.requests))
            self.assertTrue(all(not hasattr(r, "reference_images") for r in provider.requests))
            generated = json.loads(Path(result["generated_script"]).read_text(encoding="utf-8"))
            self.assertEqual(generated["identity"]["reference_set_id"], "identity_v001")


if __name__ == "__main__":
    unittest.main()
