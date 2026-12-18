"""Reference review tests use generated non-personal headers, never real photos."""

from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from app.identity.store import ASSETS_ROOT, PROJECT_ROOT, SubjectStore
from app.identity.review import ReferenceReviewManager
from app.identity.cli import main


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.attempts = []
        def forbidden(*args, **kwargs):
            self.attempts.append(True)
            raise AssertionError("NETWORK_FORBIDDEN")
        for name in ("socket.socket", "socket.create_connection", "socket.getaddrinfo"):
            self.stack.enter_context(patch(name, side_effect=forbidden))
        self.temp = tempfile.TemporaryDirectory(dir=ASSETS_ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        originals = self.root / "originals"
        originals.mkdir()
        self.files = []
        # Metadata fixtures, not full decodable images: no person is generated.
        jpeg = b"\xff\xd8\xff\xe0\x00\x04xx\xff\xc0\x00\x0b\x08" + struct.pack(">HH", 1200, 800) + b"\x01\x01\x11\x00"
        png = b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR" + struct.pack(">II", 640, 960) + b"\x08\x02\0\0\0"
        for image_id, kind, name, raw in (("real_01", "real_photo", "one.jpg", jpeg),
                ("real_02", "real_photo", "two.png", png), ("ai_01", "ai_generated", "ai.png", png)):
            path = originals / name
            path.write_bytes(raw)
            self.files.append({"image_id": image_id, "classification": kind,
                "path": path.relative_to(PROJECT_ROOT).as_posix(), "sha256": hashlib.sha256(raw).hexdigest()})
        self.store = SubjectStore(self.root / "subjects")
        self.store.register("tester", {"classification_basis": "user_confirmed",
            "source_directory": originals.relative_to(PROJECT_ROOT).as_posix(), "files": self.files})
        self.manager = ReferenceReviewManager(self.store)
        self.base_path = self.store.root / "tester/reference_sets/identity_v001.json"
        self.before = self.base_path.read_bytes()

    def tearDown(self):
        self.assertEqual(self.attempts, [])

    def approved(self):
        return self.manager.save_set("tester", "identity_v001", "review_v001",
            role_updates={"real_01": "front", "real_02": "upper_body"},
            review_updates={"real_01": "approved", "real_02": "approved"},
            selected_image_ids=["real_02", "real_01"], user_confirmed=True)

    def test_listing_separates_real_and_ai_with_resolution_size_hash(self):
        listing = self.manager.list_images("tester", "identity_v001")
        self.assertEqual([row["image_id"] for row in listing["real_photos"]], ["real_01", "real_02"])
        self.assertEqual([row["image_id"] for row in listing["ai_generated"]], ["ai_01"])
        self.assertEqual((listing["real_photos"][0]["width"], listing["real_photos"][0]["height"]), (800, 1200))
        self.assertEqual((listing["real_photos"][1]["width"], listing["real_photos"][1]["height"]), (640, 960))
        self.assertEqual(listing["real_photos"][0]["sha256"], self.files[0]["sha256"])
        self.assertGreater(listing["real_photos"][0]["size_bytes"], 0)
        self.assertEqual(listing["real_photos"][0]["review_status"], "unreviewed")
        self.assertEqual(listing["ai_generated"][0]["review_status"], "excluded")
        self.assertNotIn("path", json.dumps(listing))

    def test_ai_cannot_be_assigned_approved_or_selected(self):
        for kwargs in ({"role_updates": {"ai_01": "front"}},
                {"review_updates": {"ai_01": "approved"}, "user_confirmed": True},
                {"selected_image_ids": ["ai_01"]}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.manager.save_set("tester", "identity_v001", "bad_set", **kwargs)

    def test_approval_requires_explicit_user_confirmation(self):
        with self.assertRaises(ValueError):
            self.manager.save_set("tester", "identity_v001", "bad_set", review_updates={"real_01": "approved"})

    def test_selection_requires_approved_review_and_role(self):
        for kwargs in ({"role_updates": {"real_01": "front"}},
                {"review_updates": {"real_01": "approved"}, "user_confirmed": True}):
            with self.assertRaises(ValueError):
                self.manager.save_set("tester", "identity_v001", "bad_set", selected_image_ids=["real_01"], **kwargs)

    def test_ordered_set_roundtrip_versioning_and_old_set_preserved(self):
        saved = self.approved()
        loaded = self.store.load_reference_set("tester", "review_v001")
        self.assertEqual(saved, loaded)
        self.assertEqual(loaded["version"], 1)
        self.assertEqual(loaded["selected_image_ids"], ["real_02", "real_01"])
        next_set = self.manager.save_set("tester", "review_v001", "review_v002",
            selected_image_ids=["real_01", "real_02"])
        self.assertEqual(next_set["version"], 2)
        self.assertEqual(next_set["parent_reference_set_id"], "review_v001")
        self.assertEqual(self.base_path.read_bytes(), self.before)
        self.assertEqual(self.store.load_reference_set("tester", "review_v001"), saved)

    def test_excluded_review_is_removed_from_selection_without_touching_consent(self):
        self.store.create_consent("tester", "pending")
        self.approved()
        saved = self.manager.save_set("tester", "review_v001", "review_v002",
            review_updates={"real_02": "excluded"}, user_confirmed=True)
        self.assertEqual(saved["selected_image_ids"], ["real_01"])
        self.assertFalse(self.store.load_consent("tester", "pending")["approved"])

    def test_duplicate_unknown_and_existing_ids_are_rejected(self):
        self.approved()
        for ids in (["real_01", "real_01"], ["unknown"]):
            with self.assertRaises(ValueError):
                self.manager.save_set("tester", "review_v001", "bad_set", selected_image_ids=ids)
        with self.assertRaises(ValueError):
            self.manager.save_set("tester", "identity_v001", "review_v001")
        self.assertEqual(self.base_path.read_bytes(), self.before)

    def test_original_integrity_is_preserved_and_change_blocks_save(self):
        before = {row["path"]: (PROJECT_ROOT / row["path"]).read_bytes() for row in self.files}
        self.manager.list_images("tester", "identity_v001")
        self.approved()
        self.assertEqual(before, {p: (PROJECT_ROOT / p).read_bytes() for p in before})
        (PROJECT_ROOT / self.files[0]["path"]).write_bytes(b"changed fixture")
        with self.assertRaises(ValueError):
            self.manager.save_set("tester", "review_v001", "bad_set")
        listing = self.manager.list_images("tester", "review_v001")
        self.assertEqual(listing["real_photos"][0]["integrity"], "sha256_mismatch")

    def test_legacy_role_command_cannot_bypass_review_selection(self):
        self.manager.save_set("tester", "identity_v001", "review_v001")
        with self.assertRaises(ValueError):
            self.store.assign_role("tester", "review_v001", "bad_set", "real_01", "front")

    def test_tampered_review_cannot_select_unreviewed_or_reclassify_ai(self):
        self.approved()
        path = self.store.root / "tester/reference_sets/review_v001.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        record["reviews"]["real_01"]["status"] = "unreviewed"
        path.write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.store.load_reference_set("tester", "review_v001")

    def test_cli_list_save_and_show_roundtrip(self):
        from contextlib import redirect_stdout
        import io
        commands = [
            ["list-images", "--subject-id", "tester", "--reference-set-id", "identity_v001"],
            ["save-set", "--subject-id", "tester", "--base-set", "identity_v001", "--new-set", "review_v001",
             "--role", "real_01=front", "--review", "real_01=approved", "--user-confirmed", "--select", "real_01"],
            ["show-set", "--subject-id", "tester", "--reference-set-id", "review_v001"]]
        for command in commands:
            output = io.StringIO()
            with patch("sys.argv", ["identity", *command]), patch("app.identity.cli.SubjectStore", return_value=self.store), redirect_stdout(output):
                self.assertEqual(main(), 0)
            self.assertIsInstance(json.loads(output.getvalue()), dict)
        self.assertEqual(self.store.load_reference_set("tester", "review_v001")["selected_image_ids"], ["real_01"])


if __name__ == "__main__":
    unittest.main()
