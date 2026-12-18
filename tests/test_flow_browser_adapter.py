"""Offline adapter contracts. Fixed test bytes; no browser or generation."""

from contextlib import ExitStack
from dataclasses import replace
import hashlib
from pathlib import Path
import os
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

from app.flow.adapter import DownloadFailed, FlowAdapter, SubmissionUnknown
from app.flow.models import GenerationSettings, TaskSpec
from app.flow.policy import check_backend, PolicyBlocked
from app.flow.state_store import StoreBusy, file_lock
from app.planner.reel_plan import JOBS_ROOT


def png_fixture():
    """Fixed 1x1 RGB test pixel, unrelated to any user or AI output."""
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\0\x20\x40\x60")) + chunk(b"IEND", b""))


class BrowserAdapterTests(unittest.TestCase):
    def setUp(self):
        # Import here so RED reports a missing feature for each scenario.
        from app.flow.browser_port import BrowserPort, RemoteOperation, RemoteAsset
        from app.flow.browser_adapter import BrowserFlowAdapter, DownloadPolicy
        self.Adapter, self.Policy = BrowserFlowAdapter, DownloadPolicy
        self.Operation, self.Asset = RemoteOperation, RemoteAsset
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.network = []
        def forbidden(*args, **kwargs):
            self.network.append(True)
            raise AssertionError("NETWORK_FORBIDDEN")
        for name in ("socket.socket", "socket.create_connection", "socket.getaddrinfo", "urllib.request.urlopen"):
            stack.enter_context(patch(name, side_effect=forbidden))
        self.temp = tempfile.TemporaryDirectory(dir=JOBS_ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.task = TaskSpec("browser_test", "2026-12-03", 1, "a" * 64, ("b" * 64,),
                             GenerationSettings("offline-test-model", "image"), "test_project")
        self.now = 100.0
        operation_type, asset_type = self.Operation, self.Asset

        class FakeBrowserPort(BrowserPort):
            offline = True
            def __init__(port):
                port.connected = port.logged_in = port.project_exists_value = True
                port.submissions = port.downloads = port.calls = 0
                port.operations = {}
                port.disconnect_on_submit = False
                port.hide_operation = False
                port.fail_downloads = 0
                port.payload = png_fixture()
                port.closed = False

            def session_active(port):
                port.calls += 1
                return port.connected and not port.closed

            def is_logged_in(port):
                return port.logged_in

            def project_exists(port, project_id):
                return port.project_exists_value

            def submit(port, task, operation_key):
                port.submissions += 1
                operation = operation_type(operation_key, task.input_key, task.project_id,
                                           "remote_job_1", "submitted")
                port.operations[operation_key] = operation
                if port.disconnect_on_submit:
                    raise ConnectionError("sensitive transport detail must not be persisted")
                return operation

            def find_operation(port, project_id, operation_key, input_key):
                if port.hide_operation:
                    return None
                return port.operations.get(operation_key)

            def get_operation(port, remote_job_id):
                return next(op for op in port.operations.values() if op.remote_job_id == remote_job_id)

            def get_asset(port, asset_id):
                return asset_type(asset_id, "remote_job_1", "image/png")

            def download(port, asset, destination):
                port.downloads += 1
                if port.fail_downloads:
                    port.fail_downloads -= 1
                    raise OSError("synthetic download interruption")
                with destination.open("xb") as stream:
                    stream.write(port.payload)

            def close(port):
                port.closed = True

        self.port = FakeBrowserPort()
        ffmpeg = os.environ.get("SUNNY_TEST_FFMPEG", "ffmpeg")
        self.adapter = self.Adapter(self.port, self.root / "receipts", download_policy=self.Policy(1, 1),
                                    ffmpeg=ffmpeg, clock=lambda: self.now, wait_timeout_seconds=30)

    def tearDown(self):
        if hasattr(self, "network"):
            self.assertEqual(self.network, [])

    def reopen(self):
        return self.Adapter(self.port, self.root / "receipts", download_policy=self.Policy(1, 1),
                            ffmpeg=os.environ.get("SUNNY_TEST_FFMPEG", "ffmpeg"),
                            clock=lambda: self.now, wait_timeout_seconds=30)

    def complete(self):
        self.adapter.generate_image(self.task, "operation_1")
        self.port.operations["operation_1"] = replace(self.port.operations["operation_1"],
                                                    status="completed", asset_id="asset_1")
        self.assertEqual(self.adapter.get_generation_status("operation_1").status, "completed")

    def test_login_project_and_session(self):
        self.assertIsInstance(self.adapter, FlowAdapter)
        self.assertTrue(self.adapter.check_login())
        self.assertTrue(self.adapter.check_project("test_project"))
        self.port.project_exists_value = False
        with self.assertRaisesRegex(RuntimeError, "PROJECT_NOT_FOUND"):
            self.adapter.generate_image(self.task, "operation_1")
        self.assertEqual(self.port.submissions, 0)

    def test_login_expiry_and_disconnected_session_stop_submission(self):
        for flag, code in (("logged_in", "LOGIN_REQUIRED"), ("connected", "SESSION_UNAVAILABLE")):
            with self.subTest(flag=flag):
                setattr(self.port, flag, False)
                with self.assertRaisesRegex(RuntimeError, code):
                    self.adapter.generate_image(self.task, "operation_1")
                setattr(self.port, flag, True)
        self.assertEqual(self.port.submissions, 0)

    def test_successful_submit_records_intent_before_port_call(self):
        original = self.port.submit
        def submit(task, key):
            self.assertEqual(self.adapter.inspect(key)["state"], "submitted_unknown")
            return original(task, key)
        self.port.submit = submit
        self.assertEqual(self.adapter.generate_image(self.task, "operation_1").operation_key, "operation_1")
        self.assertEqual(self.adapter.inspect("operation_1")["state"], "submitted")
        self.assertEqual(self.port.submissions, 1)

    def test_disconnected_submission_is_reconciled_after_restart_without_resubmit(self):
        self.port.disconnect_on_submit = True
        with self.assertRaises(SubmissionUnknown):
            self.adapter.generate_image(self.task, "operation_1")
        reopened = self.reopen()
        self.assertEqual(reopened.generate_image(self.task, "operation_1").operation_key, "operation_1")
        self.assertEqual(self.port.submissions, 1)
        self.assertNotIn("sensitive", reopened.ledger.path.read_text())

    def test_unidentifiable_operation_requires_manual_review_and_never_resubmits(self):
        self.port.disconnect_on_submit = self.port.hide_operation = True
        for adapter in (self.adapter, self.reopen(), self.reopen()):
            with self.assertRaises(SubmissionUnknown):
                adapter.generate_image(self.task, "operation_1")
        self.assertTrue(self.adapter.inspect("operation_1")["manual_review_required"])
        self.assertEqual(self.port.submissions, 1)

    def test_duplicate_key_with_changed_input_is_blocked(self):
        self.adapter.generate_image(self.task, "operation_1")
        with self.assertRaisesRegex(ValueError, "OPERATION_KEY_INPUT_MISMATCH"):
            self.adapter.generate_image(replace(self.task, prompt_hash="c" * 64), "operation_1")
        self.assertEqual(self.port.submissions, 1)

    def test_identical_key_is_reconciled_without_another_submission(self):
        self.adapter.generate_image(self.task, "operation_1")
        self.reopen().generate_image(self.task, "operation_1")
        self.assertEqual(self.port.submissions, 1)

    def test_login_expiry_is_recorded_and_existing_operation_is_resumed(self):
        self.adapter.generate_image(self.task, "operation_1")
        self.port.logged_in = False
        with self.assertRaisesRegex(RuntimeError, "LOGIN_REQUIRED"):
            self.adapter.get_generation_status("operation_1")
        self.assertEqual(self.adapter.inspect("operation_1")["state"], "needs_login")
        self.port.logged_in = True
        self.assertEqual(self.reopen().get_generation_status("operation_1").status, "generating")
        self.assertEqual(self.port.submissions, 1)

    def test_failed_intent_save_prevents_submission(self):
        with patch.object(self.adapter.ledger, "update", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                self.adapter.generate_image(self.task, "operation_1")
        self.assertEqual(self.port.submissions, 0)

    def test_failed_receipt_save_after_acceptance_never_resubmits(self):
        with patch.object(self.adapter, "_set", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                self.adapter.generate_image(self.task, "operation_1")
        self.assertEqual(self.adapter.inspect("operation_1")["state"], "submitted_unknown")
        self.reopen().generate_image(self.task, "operation_1")
        self.assertEqual(self.port.submissions, 1)

    def test_same_input_under_new_key_is_blocked(self):
        self.adapter.generate_image(self.task, "operation_1")
        with self.assertRaisesRegex(ValueError, "DUPLICATE_BROWSER_INPUT"):
            self.adapter.generate_image(self.task, "operation_2")
        self.assertEqual(self.port.submissions, 1)

    def test_generation_timeout_is_unknown_and_late_completion_recovers(self):
        self.adapter.generate_image(self.task, "operation_1")
        self.port.operations["operation_1"] = replace(self.port.operations["operation_1"], status="generating")
        self.assertEqual(self.adapter.get_generation_status("operation_1").status, "generating")
        self.now = 131
        self.assertEqual(self.adapter.get_generation_status("operation_1").status, "unknown")
        self.assertEqual(self.adapter.inspect("operation_1")["error"], "GENERATION_WAIT_TIMEOUT")
        self.port.operations["operation_1"] = replace(self.port.operations["operation_1"],
                                                    status="completed", asset_id="asset_1")
        self.assertEqual(self.reopen().get_generation_status("operation_1").status, "completed")
        self.assertEqual(self.port.submissions, 1)

    def test_remote_identity_mismatch_requires_manual_review(self):
        self.adapter.generate_image(self.task, "operation_1")
        self.port.operations["operation_1"] = replace(self.port.operations["operation_1"], input_key="c" * 64)
        self.assertEqual(self.adapter.get_generation_status("operation_1").status, "unknown")
        self.assertTrue(self.adapter.inspect("operation_1")["manual_review_required"])
        self.assertEqual(self.port.submissions, 1)

    def test_download_failure_retries_download_only_and_verifies_file(self):
        self.complete()
        self.port.fail_downloads = 1
        output = self.root / "downloads" / "result.png"
        with self.assertRaises(DownloadFailed):
            self.adapter.download("asset_1", output)
        self.assertEqual(self.adapter.inspect("operation_1")["state"], "download_failed")
        self.assertFalse(output.exists())
        self.assertEqual(self.reopen().download("asset_1", output), output)
        info = self.adapter.inspect("operation_1")["artifact"]
        self.assertEqual(info["sha256"], hashlib.sha256(png_fixture()).hexdigest())
        self.assertEqual((info["width"], info["height"], info["media_type"]), (1, 1, "image/png"))
        self.assertEqual(info["size_bytes"], len(png_fixture()))
        before = output.stat().st_mtime_ns
        self.adapter.download("asset_1", output)
        self.assertEqual(output.stat().st_mtime_ns, before)
        self.assertEqual((self.port.submissions, self.port.downloads), (1, 2))

    def test_download_rejects_wrong_format_truncation_and_dimensions(self):
        self.complete()
        for payload in (b"<html>login</html>", png_fixture()[:40]):
            self.port.payload = payload
            with self.assertRaises(DownloadFailed):
                self.adapter.download("asset_1", self.root / "invalid.png")
            self.assertFalse((self.root / "invalid.png").exists())
        self.port.payload = png_fixture()
        wrong_size = self.Adapter(self.port, self.root / "receipts", download_policy=self.Policy(9, 16),
                                  ffmpeg=os.environ.get("SUNNY_TEST_FFMPEG", "ffmpeg"))
        with self.assertRaises(DownloadFailed):
            wrong_size.download("asset_1", self.root / "wrong_size.png")

    def test_decoder_failure_and_byte_limit_prevent_publication(self):
        self.complete()
        # A valid header/shape is insufficient when full decoding fails.
        with patch("app.flow.browser_adapter.run_tool", side_effect=[
            '{"streams":[{"codec_type":"video","codec_name":"png","width":1,"height":1}]}',
            RuntimeError("decode failure")]):
            with self.assertRaises(DownloadFailed):
                self.adapter.download("asset_1", self.root / "bad_decode.png")
        small = self.Adapter(self.port, self.root / "receipts", download_policy=self.Policy(1, 1, max_bytes=8))
        with self.assertRaises(DownloadFailed):
            small.download("asset_1", self.root / "oversized.png")
        self.assertFalse((self.root / "bad_decode.png").exists())
        self.assertFalse((self.root / "oversized.png").exists())

    def test_existing_file_and_changed_download_are_never_overwritten(self):
        self.complete()
        output = self.root / "existing.png"
        output.write_bytes(b"existing user file")
        with self.assertRaises(FileExistsError):
            self.adapter.download("asset_1", output)
        self.assertEqual(output.read_bytes(), b"existing user file")
        output = self.root / "new.png"
        self.adapter.download("asset_1", output)
        output.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "ARTIFACT_CHANGED"):
            self.adapter.download("asset_1", output)
        self.assertEqual(output.read_bytes(), b"changed")

    def test_state_save_failure_after_publish_recovers_without_download(self):
        self.complete()
        output = self.root / "recover.png"
        from app.flow import browser_adapter as module
        original = module.os.link
        def publish(source, target):
            original(source, target)
            raise OSError("simulated interruption after publication")
        with patch.object(module.os, "link", side_effect=publish):
            with self.assertRaises(DownloadFailed):
                self.adapter.download("asset_1", output)
        self.assertEqual(self.reopen().download("asset_1", output), output)
        self.assertEqual(self.port.downloads, 1)

    def test_actual_receipt_save_failure_after_publication_recovers(self):
        self.complete()
        output = self.root / "recover_save.png"
        original = self.adapter._set
        def save(key, **changes):
            if changes.get("state") == "downloaded":
                raise OSError("simulated state disk failure")
            return original(key, **changes)
        with patch.object(self.adapter, "_set", side_effect=save):
            with self.assertRaises(DownloadFailed):
                self.adapter.download("asset_1", output)
        self.assertTrue(output.is_file())
        self.assertEqual(self.reopen().download("asset_1", output), output)
        self.assertEqual(self.port.downloads, 1)

    def test_wrong_remote_asset_identity_is_not_downloaded(self):
        self.complete()
        self.port.get_asset = lambda asset_id: self.Asset(asset_id, "wrong_remote_job", "image/png")
        with self.assertRaises(DownloadFailed):
            self.adapter.download("asset_1", self.root / "wrong_asset.png")
        self.assertEqual(self.port.downloads, 0)

    def test_incomplete_remote_asset_is_not_downloadable(self):
        self.adapter.generate_image(self.task, "operation_1")
        self.port.operations["operation_1"] = replace(self.port.operations["operation_1"],
                                                    status="generating", asset_id="asset_1")
        self.adapter.get_generation_status("operation_1")
        with self.assertRaises(DownloadFailed):
            self.adapter.download("asset_1", self.root / "premature.png")
        self.assertEqual(self.port.downloads, 0)

    def test_manual_review_ambiguity_blocks_previously_completed_asset(self):
        self.complete()
        self.port.logged_in = False
        with self.assertRaisesRegex(RuntimeError, "LOGIN_REQUIRED"):
            self.adapter.get_generation_status("operation_1")
        self.port.logged_in = True
        self.port.operations["operation_1"] = replace(self.port.operations["operation_1"], input_key="d" * 64)
        self.assertEqual(self.adapter.get_generation_status("operation_1").status, "unknown")
        with self.assertRaises(DownloadFailed):
            self.adapter.download("asset_1", self.root / "ambiguous_asset.png")
        self.assertEqual(self.port.downloads, 0)

    def test_live_ports_personal_media_and_uploads_are_blocked_before_port_calls(self):
        self.port.offline = False
        with self.assertRaisesRegex(RuntimeError, "LIVE_BROWSER_DISABLED"):
            self.reopen()
        self.assertEqual(self.port.calls, 0)
        self.port.offline = True
        with self.assertRaisesRegex(RuntimeError, "PERSONAL_MEDIA_DISABLED"):
            self.adapter.generate_image(replace(self.task, contains_personal_media=True), "operation_1")
        with self.assertRaisesRegex(RuntimeError, "REFERENCE_UPLOAD_DISABLED"):
            self.adapter.register_references(("b" * 64,))
        with self.assertRaises(PolicyBlocked):
            check_backend(self.adapter, self.task)
        self.assertEqual(self.port.calls, 0)

    def test_operation_lock_blocks_concurrent_submission(self):
        with file_lock(self.adapter.operation_lock_path("operation_1")):
            with self.assertRaises(StoreBusy):
                self.adapter.generate_image(self.task, "operation_1")
        self.assertEqual(self.port.submissions, 0)

    def test_close_prevents_further_calls(self):
        self.adapter.close()
        self.assertTrue(self.port.closed)
        with self.assertRaisesRegex(RuntimeError, "SESSION_UNAVAILABLE"):
            self.adapter.generate_image(self.task, "operation_1")


if __name__ == "__main__":
    unittest.main()
