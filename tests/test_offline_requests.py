"""No real pictures, providers, credentials or networking in assembly tests."""

from contextlib import ExitStack, redirect_stdout
from dataclasses import replace
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.identity.store import ASSETS_ROOT, PROJECT_ROOT, SubjectStore
from app.identity.review import ReferenceReviewManager
from app.identity.reference_resolver import resolve_references, validate_reference_request
from app.image_generator.base import SceneChanges
from app.image_generator.offline_requests import assemble_job, write_report, main
from app.image_generator.prompt_builder import build_prompts
from app.planner.reel_plan import JOBS_ROOT, create_plan, save_plan


EXPECTED = (("real_01", "front"), ("real_03", "left_45"), ("real_05", "upper_body"), ("real_07", "full_body"))


class OfflineRequestTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.network_attempts, self.key_attempts = [], []
        def no_network(*args, **kwargs):
            self.network_attempts.append(True)
            raise AssertionError("NETWORK_FORBIDDEN")
        for name in ("socket.socket", "socket.create_connection", "socket.getaddrinfo", "urllib.request.urlopen"):
            self.stack.enter_context(patch(name, side_effect=no_network))
        original_getitem = os._Environ.__getitem__
        def no_key(environment, key):
            if str(key).upper() in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
                self.key_attempts.append(True)
                raise AssertionError("API_KEY_ACCESS_FORBIDDEN")
            return original_getitem(environment, key)
        self.stack.enter_context(patch.object(os._Environ, "__getitem__", no_key))
        self.temp = tempfile.TemporaryDirectory(dir=ASSETS_ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        originals = self.root / "originals"
        originals.mkdir()
        files = []
        for i in range(1, 11):
            image_id = f"real_{i:02}" if i <= 8 else f"ai_{i-8:02}"
            path = originals / f"{image_id}.jpg"
            path.write_bytes(f"non-personal hash fixture {i}".encode())
            files.append({"image_id": image_id, "path": path.relative_to(PROJECT_ROOT).as_posix(),
                "classification": "real_photo" if i <= 8 else "ai_generated",
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
        self.store = SubjectStore(self.root / "subjects")
        self.store.register("sunny_fixture", {"classification_basis": "user_confirmed",
            "source_directory": originals.relative_to(PROJECT_ROOT).as_posix(), "files": files})
        ReferenceReviewManager(self.store).save_set("sunny_fixture", "identity_v001", "review_v002",
            role_updates=dict(EXPECTED), review_updates={i: "approved" for i, _ in EXPECTED},
            selected_image_ids=[i for i, _ in EXPECTED], user_confirmed=True)
        self.store.create_consent("sunny_fixture", "consent_v001")
        self.plan = create_plan("아침 챙겨 먹기")
        self.jobs = tempfile.TemporaryDirectory(dir=JOBS_ROOT)
        self.addCleanup(self.jobs.cleanup)

    def assemble(self, **kwargs):
        return assemble_job(self.plan, "sunny_fixture", "review_v002", "consent_v001", store=self.store, **kwargs)

    def tearDown(self):
        self.assertEqual(self.network_attempts, [])
        self.assertEqual(self.key_attempts, [])

    def test_four_references_keep_review_set_order_roles_and_hashes(self):
        job = self.assemble()
        self.assertEqual(tuple((r.image_id, r.role) for r in job.references), EXPECTED)
        self.assertEqual(len(job.requests), 5)
        for request in job.requests:
            self.assertEqual(request.reference_roles, EXPECTED)
            self.assertEqual(request.reference_image_ids, tuple(i for i, _ in EXPECTED))
            self.assertTrue(validate_reference_request(request, self.store))
        self.assertTrue(all(len(r.sha256) == 64 for r in job.references))

    def test_unapproved_reference_is_blocked(self):
        ReferenceReviewManager(self.store).save_set("sunny_fixture", "identity_v001", "unreviewed")
        with self.assertRaises(ValueError):
            resolve_references(self.store, "sunny_fixture", "unreviewed", (("real_02", "front"),))
        path = self.store.root / "sunny_fixture/reference_sets/review_v002.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        record["reviews"]["real_01"] = {"status": "unreviewed", "reviewed_at": None, "confirmation": None}
        path.write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "ONLY_APPROVED"):
            self.assemble()

    def test_changed_source_hash_is_blocked(self):
        catalog = self.store.load_catalog("sunny_fixture")
        (PROJECT_ROOT / catalog["images"][0]["path"]).write_bytes(b"changed fixture")
        with self.assertRaisesRegex(ValueError, "INTEGRITY"):
            self.assemble()

    def test_ai_reference_and_missing_reference_are_blocked(self):
        with self.assertRaises(ValueError):
            resolve_references(self.store, "sunny_fixture", "review_v002", (("ai_01", "front"),))
        with self.assertRaises(ValueError):
            resolve_references(self.store, "sunny_fixture", "identity_v001")
        request = self.assemble().requests[0]
        with self.assertRaises(ValueError):
            validate_reference_request(replace(request, reference_image_ids=()), self.store)

    def test_request_role_order_and_selection_must_match_registered_set(self):
        request = self.assemble().requests[0]
        bad = [replace(request, reference_roles=(("real_01", "full_body"), *EXPECTED[1:])),
               replace(request, reference_roles=tuple(reversed(EXPECTED))),
               replace(request, reference_image_ids=("real_02", *request.reference_image_ids[1:]))]
        for item in bad:
            with self.subTest(item=item.scene_id), self.assertRaises(ValueError):
                validate_reference_request(item, self.store)

    def test_scene_clothing_background_pose_and_action_are_explicit(self):
        edits = {1: SceneChanges(clothing="남색 셔츠", background="밝은 실내", location="사무실",
                                 pose="책상 앞에 앉기", action="물컵을 들기")}
        job = self.assemble(edits=edits)
        request = job.requests[0]
        self.assertEqual(request.scene_changes, edits[1])
        for value in ("남색 셔츠", "밝은 실내", "사무실", "책상 앞에 앉기", "물컵을 들기"):
            self.assertIn(value, request.prompt)
        self.assertIsNone(job.requests[1].scene_changes.clothing)
        self.assertEqual(job.requests[1].scene_changes.action, self.plan["scenes"][1]["video_description"])

    def test_identity_features_and_unspecified_appearance_are_preserved(self):
        request = self.assemble().requests[0]
        for text in ("얼굴 정체성", "얼굴형", "눈", "코", "입", "피부색", "지정하지 않은", "헤어스타일"):
            self.assertIn(text, request.prompt)
        self.assertNotIn("실제 얼굴 참조 없이", request.prompt)
        self.assertNotIn("실제 인물 얼굴 복제", request.negative_prompt)
        self.assertIn("face_shape", request.preserve_features)
        self.assertIn("skin_tone", request.preserve_features)

    def test_hair_change_requires_permission_and_explicit_description(self):
        with self.assertRaises(ValueError):
            self.assemble(edits={1: SceneChanges(hairstyle="단발")})
        request = self.assemble(allow_hair_change=True, edits={1: SceneChanges(hairstyle="단발")}).requests[0]
        self.assertIn("단발", request.prompt)
        self.assertIn("헤어스타일: 참조 사진 유지", self.assemble(allow_hair_change=True).requests[0].prompt)

    def test_provider_selection_never_constructs_or_generates_images(self):
        with patch("app.image_generator.pipeline.select_provider", side_effect=AssertionError("NO_PROVIDER")), \
             patch("app.image_generator.gemini_provider.GeminiImageProvider.generate", side_effect=AssertionError("NO_IMAGE")), \
             patch("app.image_generator.mock_provider.MockImageProvider.generate", side_effect=AssertionError("NO_IMAGE")):
            for provider in ("gemini", "mock"):
                self.assertEqual(self.assemble(provider=provider).provider, provider)

    def test_consent_and_originals_are_preserved_and_report_has_no_paths_or_bytes(self):
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        job = self.assemble()
        report = job.to_dict()
        text = json.dumps(report, ensure_ascii=False)
        self.assertFalse(report["external_execution_enabled"])
        self.assertFalse(report["transfer_authorized"])
        self.assertEqual(report["images_generated"], 0)
        self.assertNotIn("originals", text)
        self.assertNotIn("non-personal hash fixture", text)
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        self.assertFalse(self.store.load_consent("sunny_fixture", "consent_v001")["approved"])

    def test_mock_prompts_and_invalid_scene_edits_are_preserved_or_rejected(self):
        original = build_prompts(self.plan)
        self.assemble()
        self.assertEqual(build_prompts(self.plan), original)
        for edits in ({99: SceneChanges(clothing="셔츠")}, {1: {"skin_tone": "change"}}):
            with self.assertRaises(ValueError):
                self.assemble(edits=edits)

    def test_report_is_new_jobs_json_and_cli_is_offline(self):
        folder = Path(self.jobs.name)
        source, output = folder / "script.json", folder / "requests.json"
        save_plan(self.plan, source)
        report = self.assemble().to_dict()
        write_report(report, output)
        before = output.read_bytes()
        with self.assertRaises(FileExistsError):
            write_report(report, output)
        self.assertEqual(before, output.read_bytes())
        args = ["offline", "--script", str(source), "--subject-id", "sunny_fixture", "--reference-set-id", "review_v002",
                "--consent-id", "consent_v001", "--provider", "gemini"]
        capture = io.StringIO()
        with patch("sys.argv", args), patch("app.image_generator.offline_requests.SubjectStore", return_value=self.store), redirect_stdout(capture):
            self.assertEqual(main(), 0)
        self.assertEqual(json.loads(capture.getvalue())["mode"], "offline_reference_requests")


if __name__ == "__main__":
    unittest.main()
