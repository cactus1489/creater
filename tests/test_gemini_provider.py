"""Offline contract tests: synthetic image bytes only; sockets are forbidden."""

import base64
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import socket
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

from app.identity.store import ASSETS_ROOT, PROJECT_ROOT, SubjectStore
from app.image_generator.base import ImageRequest
from app.image_generator.gemini_provider import GeminiImageProvider, build_payload, save_response
from app.image_generator.gemini_costs import estimate_job, write_estimate
from app.image_generator.pipeline import select_provider, run_pipeline
from app.planner.reel_plan import JOBS_ROOT, create_plan, save_plan


def png():
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 768, 1376, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress((b"\0" + b"\x20\x40\x60" * 768) * 1376)) + chunk(b"IEND", b""))


class GeminiTests(unittest.TestCase):
    def setUp(self):
        self.network_attempts = []
        def forbidden(*args, **kwargs):
            self.network_attempts.append(True)
            raise AssertionError("NETWORK_FORBIDDEN")
        self.stack = __import__("contextlib").ExitStack()
        self.addCleanup(self.stack.close)
        for name in ("socket.socket", "socket.create_connection", "socket.getaddrinfo"):
            self.stack.enter_context(patch(name, side_effect=forbidden))
        self.stack.enter_context(patch.dict("os.environ", {"GEMINI_API_KEY": "fake-offline-key"}))
        self.temp = tempfile.TemporaryDirectory(dir=ASSETS_ROOT)
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        source = root / "originals"
        source.mkdir()
        image = source / "fixture.png"
        image.write_bytes(png())
        self.store = SubjectStore(root / "subjects")
        self.store.register("tester", {"classification_basis": "user_confirmed",
            "source_directory": source.relative_to(PROJECT_ROOT).as_posix(), "files": [{
                "image_id": "ref_01", "path": image.relative_to(PROJECT_ROOT).as_posix(),
                "classification": "real_photo", "sha256": hashlib.sha256(image.read_bytes()).hexdigest()}]})
        self.store.assign_role("tester", "identity_v001", "selected_v001", "ref_01", "front")
        self.store.create_consent("tester", "pending")
        self.request = ImageRequest(1, "synthetic scene", "no text", width=768, height=1376,
            subject_id="tester", reference_set_id="selected_v001", consent_id="pending",
            reference_image_ids=("ref_01",), model="gemini-3.1-flash-image", output_resolution="1K")
        self.jobs = tempfile.TemporaryDirectory(dir=JOBS_ROOT)
        self.addCleanup(self.jobs.cleanup)
        self.output = Path(self.jobs.name) / "scene.png"
        self.response = {"candidates": [{"content": {"role": "model", "parts": [{"inlineData": {
            "mimeType": "image/png", "data": base64.b64encode(png()).decode()}}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 100, "candidatesTokenCount": 1120, "totalTokenCount": 1220},
            "modelVersion": "gemini-3.1-flash-image", "responseId": "synthetic-response"}

    def provider(self, request=None, budget="1"):
        return GeminiImageProvider(store=self.store, requests=[request or self.request], budget_usd=budget,
                                   input_tokens=1000, output_text_tokens=1000)

    def approve(self, service="google_gemini"):
        self.store.create_consent("tester", "approved", approved=True, services=[service],
            purposes=["reference_image_generation"], approved_at=datetime.now(timezone.utc).isoformat())
        return replace(self.request, consent_id="approved")

    def tearDown(self):
        self.assertEqual(self.network_attempts, [])

    def test_missing_key_is_safe_and_no_output(self):
        with patch.dict("os.environ", {}, clear=True), self.assertRaisesRegex(ValueError, "API_KEY_MISSING"):
            self.provider().generate(self.request, self.output)
        self.assertFalse(self.output.exists())

    def test_unapproved_consent_blocks(self):
        with self.assertRaises(PermissionError):
            self.provider().generate(self.request, self.output)
        self.assertFalse(self.output.exists())

    def test_wrong_service_blocks(self):
        request = self.approve("other_service")
        with self.assertRaises(PermissionError):
            self.provider(request).generate(request, self.output)

    def test_valid_consent_still_cannot_execute_network(self):
        request = self.approve()
        with self.assertRaisesRegex(PermissionError, "EXTERNAL_PROVIDER_EXECUTION_DISABLED"):
            self.provider(request).generate(request, self.output)
        self.assertFalse(self.output.exists())

    def test_budget_excess_and_unplanned_request_block(self):
        request = self.approve()
        with self.assertRaisesRegex(ValueError, "BUDGET_EXCEEDED"):
            self.provider(request, ".001").generate(request, self.output)
        with self.assertRaisesRegex(ValueError, "REQUEST_NOT_IN_JOB"):
            self.provider(request).generate(replace(request, scene_id=2), self.output)

    def test_reference_id_must_be_selected(self):
        request = replace(self.approve(), reference_image_ids=("unselected",))
        with self.assertRaisesRegex(PermissionError, "REFERENCE_IDS_NOT_SELECTED"):
            self.provider(request).generate(request, self.output)

    def test_costs_include_inputs_thinking_and_all_scenes(self):
        report = estimate_job([self.request, replace(self.request, scene_id=2)], "1", 1000, 1000)
        self.assertEqual(report["estimated_total_usd"], "0.141000")
        self.assertEqual(report["scenes"][0]["estimated_usd"], "0.070500")
        pro = replace(self.request, model="gemini-3-pro-image")
        self.assertEqual(estimate_job([pro], "1", 1000, 1000)["estimated_total_usd"], "0.148000")

    def test_invalid_estimates_are_rejected(self):
        for budget in ("NaN", "Infinity", "-1", "0"):
            with self.subTest(budget=budget), self.assertRaises(ValueError):
                estimate_job([self.request], budget, 1000, 1000)
        for request in (replace(self.request, model="unknown"), replace(self.request, output_resolution="8K")):
            with self.assertRaises(ValueError):
                estimate_job([request], "1", 1000, 1000)
        with self.assertRaises(ValueError):
            estimate_job([self.request, self.request], "1", 1000, 1000)

    def test_estimate_report_is_private_and_never_overwritten(self):
        report = estimate_job([self.request], "1", 1000, 1000)
        path = self.output.with_suffix(".json")
        write_estimate(report, path)
        before = path.read_bytes()
        with self.assertRaises(FileExistsError):
            write_estimate(report, path)
        self.assertEqual(path.read_bytes(), before)
        self.assertNotIn(self.request.prompt, before.decode())
        self.assertNotIn("fake-offline-key", before.decode())

    def test_payload_contains_reference_bytes_and_generation_config_only_locally(self):
        payload = build_payload(self.request, {"ref_01": ("image/png", png())})
        self.assertEqual(payload["generationConfig"]["imageConfig"], {"aspectRatio": "9:16", "imageSize": "1K"})
        self.assertEqual(base64.b64decode(payload["contents"][0]["parts"][1]["inlineData"]["data"]), png())
        self.assertNotIn("tester", json.dumps(payload))
        with self.assertRaises(ValueError):
            build_payload(self.request, {})

    def test_mock_api_response_is_validated_and_saved_unchanged(self):
        result = save_response(self.request, self.response, self.output)
        self.assertEqual(self.output.read_bytes(), png())
        self.assertEqual(result["scene_id"], 1)
        self.assertEqual(result["sha256"], hashlib.sha256(png()).hexdigest())
        with self.assertRaises(FileExistsError):
            save_response(self.request, self.response, self.output)

    def test_bad_response_mime_base64_png_dimensions_and_safety_are_rejected(self):
        responses = [{}, {"promptFeedback": {"blockReason": "SAFETY"}},
            {"candidates": [{"finishReason": "SAFETY", "content": {"parts": []}}]}]
        for mime, data in (("image/jpeg", "AA=="), ("image/png", "!invalid"),
                           ("image/png", base64.b64encode(b"not png").decode())):
            responses.append({"candidates": [{"finishReason": "STOP", "content": {"parts": [
                {"inlineData": {"mimeType": mime, "data": data}}]}}]})
        for response in responses:
            with self.subTest(response=response), self.assertRaises(ValueError):
                save_response(self.request, response, self.output)
            self.assertFalse(self.output.exists())
        with self.assertRaises(ValueError):
            save_response(replace(self.request, width=1), self.response, self.output)

    def test_api_errors_timeout_and_private_message_are_normalized(self):
        for response, status, code in (({"error": {"message": "SECRET"}}, 429, "API_RATE_LIMIT"),
            (TimeoutError("SECRET"), 200, "API_TIMEOUT"), (OSError("SECRET"), 200, "API_ERROR")):
            with self.subTest(code=code), self.assertRaisesRegex(ValueError, code) as caught:
                save_response(self.request, response, self.output, http_status=status)
            self.assertNotIn("SECRET", str(caught.exception))

    def test_pipeline_selects_gemini_but_blocks_before_output(self):
        script = Path(self.jobs.name) / "script.json"
        save_plan(create_plan("아침"), script)
        with self.assertRaisesRegex(ValueError, "외부 Provider"):
            run_pipeline(script, Path(self.jobs.name) / "generated", select_provider("gemini"))
        self.assertFalse((Path(self.jobs.name) / "generated").exists())


if __name__ == "__main__":
    unittest.main()
