"""Read-only status queries against synthetic ledgers; no network or media."""

from contextlib import ExitStack, redirect_stdout, redirect_stderr
from dataclasses import replace
from datetime import datetime, timezone, timedelta
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from app.flow.models import TaskSpec, GenerationSettings, JobState
from app.flow.policy import RunApproval, DailyLimits, PriceRule
from app.flow.state_store import StateStore, file_lock
from app.flow.fake_adapter import FakeFlowAdapter
from app.flow.engine import FlowEngine
from app.flow.status import read_status, main
from app.planner.reel_plan import JOBS_ROOT


NOW = datetime(2026, 12, 2, tzinfo=timezone.utc)


class StatusTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.network_attempts = []
        def forbidden(*args, **kwargs):
            self.network_attempts.append(True)
            raise AssertionError("NETWORK_FORBIDDEN")
        for name in ("socket.socket", "socket.create_connection", "socket.getaddrinfo", "urllib.request.urlopen"):
            self.stack.enter_context(patch(name, side_effect=forbidden))
        self.temp = tempfile.TemporaryDirectory(dir=JOBS_ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = StateStore(self.root / "state")
        self.done = TaskSpec("job_done", "2026-12-02", 1, "a" * 64, ("b" * 64,), GenerationSettings("fake-image-v1", "image"))
        self.unknown = replace(self.done, job_id="job_unknown", prompt_hash="c" * 64)
        self.pending = replace(self.done, job_id="job_pending", prompt_hash="d" * 64)
        for task in (self.done, self.unknown, self.pending):
            self.store.register(task, now=NOW)
        rule = PriceRule("fake-image-v1", "image", "2", source="synthetic_fixture")
        for task, scenario in ((self.done, "normal"), (self.unknown, "unknown")):
            approval = RunApproval(task.input_key, True, True, True, "google_flow",
                                   ("reference_upload", "image_generation"), "synthetic_only")
            engine = FlowEngine(self.store, FakeFlowAdapter(self.root / "backend", scenario=scenario),
                                rules=[rule], limits=DailyLimits(10, "20"), clock=lambda: NOW)
            engine.tick(task.job_id, approval)

    def tearDown(self):
        self.assertEqual(self.network_attempts, [])

    def cli(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = main(["status", "--ledger", str(self.store.path), *args])
        return code, stdout.getvalue(), stderr.getvalue()

    def test_all_jobs_and_default_query_have_required_fields(self):
        report = read_status(self.store.path)
        self.assertEqual(report["total_jobs"], 3)
        self.assertEqual({row["job_id"] for row in report["jobs"]}, {"job_done", "job_unknown", "job_pending"})
        row = next(row for row in report["jobs"] if row["job_id"] == "job_done")
        self.assertEqual(row["purpose"], "image_generation")
        self.assertEqual(row["service"], "fake_flow")
        self.assertEqual(row["submitted_at"], NOW.isoformat())
        self.assertEqual(row["attempts"], 1)
        self.assertEqual(row["download_status"], "downloaded")
        self.assertEqual(row["estimated_credits"], "2")
        self.assertEqual(row["actual_credits"], "2")
        self.assertEqual(row["unconfirmed_reserved_credits"], "0")
        with patch("app.flow.status.DEFAULT_LEDGER", self.store.path), redirect_stdout(io.StringIO()) as output:
            self.assertEqual(main(["status"]), 0)
        self.assertIn("job_done", output.getvalue())

    def test_specific_job_query(self):
        report = read_status(self.store.path, job_id="job_done")
        self.assertEqual(report["matching_jobs"], 1)
        self.assertEqual([row["job_id"] for row in report["jobs"]], ["job_done"])

    def test_nonexistent_job_has_clear_error_and_nonzero_exit(self):
        code, _, error = self.cli("--job-id", "not_registered")
        self.assertEqual(code, 1)
        self.assertIn("FLOW_JOB_NOT_FOUND", error)

    def test_missing_ledger_does_not_create_directory_or_lock(self):
        missing = self.root / "not_created/state/flow_state.json"
        with self.assertRaisesRegex(ValueError, "FLOW_LEDGER_NOT_FOUND"):
            read_status(missing)
        self.assertFalse(missing.parent.exists())

    def test_corrupt_json_and_wrong_schema_fail_without_overwriting(self):
        for raw in ("{broken json", '{"schema_version": 9, "simulation": true, "jobs": {}}'):
            self.store.path.write_text(raw, encoding="utf-8")
            code, _, error = self.cli()
            self.assertEqual(code, 1)
            self.assertIn("FLOW_LEDGER_CORRUPT", error)
            self.assertEqual(self.store.path.read_text(encoding="utf-8"), raw)

    def test_json_output_and_json_error_are_parseable(self):
        code, output, error = self.cli("--all", "--json")
        self.assertEqual(code, 0)
        self.assertEqual(error, "")
        self.assertEqual(json.loads(output)["matching_jobs"], 3)
        code, output, error = self.cli("--job-id", "missing", "--json")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output)["error"]["code"], "FLOW_JOB_NOT_FOUND")
        self.assertEqual(error, "")

    def test_query_preserves_sha_and_does_not_create_any_lock_or_file(self):
        for path in self.root.rglob("*.lock"):
            path.unlink()  # New test fixture locks only; query must not recreate them.
        before = {p: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
                  for p in self.root.rglob("*") if p.is_file()}
        with patch("app.flow.state_store.file_lock", side_effect=AssertionError("NO_LOCK")), \
             patch.object(StateStore, "update", side_effect=AssertionError("NO_MUTATION")), \
             patch.object(FlowEngine, "tick", side_effect=AssertionError("NO_ENGINE")):
            self.assertEqual(self.cli("--all")[0], 0)
            self.assertEqual(self.cli("--json")[0], 0)
        after = {p: (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
                 for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(before, after)
        self.assertEqual(list(self.root.rglob("*.lock")), [])

    def test_submitted_unknown_is_separate_and_reservation_is_preserved(self):
        report = read_status(self.store.path)
        self.assertEqual(report["submitted_unknown_job_ids"], ["job_unknown"])
        row = next(row for row in report["jobs"] if row["job_id"] == "job_unknown")
        self.assertEqual(row["state"], "submitted_unknown")
        self.assertIsNone(row["actual_credits"])
        self.assertEqual(row["unconfirmed_reserved_credits"], "2")
        self.assertIn("자동 재생성 금지", self.cli()[1])

    def test_pending_cost_is_unknown_instead_of_zero(self):
        row = read_status(self.store.path, job_id="job_pending")["jobs"][0]
        self.assertIsNone(row["estimated_credits"])
        self.assertIsNone(row["actual_credits"])
        self.assertEqual(row["unconfirmed_reserved_credits"], "0")
        self.assertIn("미확인", self.cli("--job-id", "job_pending")[1])

    def test_unconfirmed_rate_does_not_invent_or_erase_recorded_cost(self):
        data = json.loads(self.store.path.read_text(encoding="utf-8"))
        del data["jobs"]["job_unknown"]["cost_records"][0]["rate_snapshot"]
        self.store.path.write_text(json.dumps(data), encoding="utf-8")
        row = read_status(self.store.path, job_id="job_unknown")["jobs"][0]
        self.assertIsNone(row["estimated_credits"])
        self.assertEqual(row["recorded_estimated_credits"], "2")
        self.assertEqual(row["unconfirmed_reserved_credits"], "2")
        self.assertEqual(row["pricing_status"], "unconfirmed")

    def test_pagination_keeps_full_selection_state_summary(self):
        report = read_status(self.store.path, page=2, page_size=1)
        self.assertEqual(report["total_pages"], 3)
        self.assertEqual(len(report["jobs"]), 1)
        self.assertEqual(sum(report["state_summary"].values()), 3)
        self.assertEqual(report["state_summary"]["submitted_unknown"], 1)

    def assert_cli_page_size(self, size):
        before = self.store.path.read_bytes()
        args = ["--all", "--page", "1", "--page-size", str(size)]
        code, output, error = self.cli(*args)
        self.assertEqual((code, error), (0, ""))
        self.assertIn(f"페이지 크기 {size}", output)
        self.assertNotIn("0", output.splitlines())
        result = subprocess.run(
            [sys.executable, "-B", "-m", "app.flow", "status", "--ledger", str(self.store.path),
             *args, "--json"], capture_output=True, text=True, encoding="utf-8", timeout=20)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        report = json.loads(result.stdout)  # Also rejects a stray printed exit code.
        self.assertEqual(report["page_size"], size)
        self.assertEqual(report["page"], 1)
        self.assertEqual(report["total_pages"], (3 + size - 1) // size)
        self.assertEqual([row["job_id"] for row in report["jobs"]],
                         ["job_done", "job_pending", "job_unknown"][:size])
        self.assertEqual(sum(report["state_summary"].values()), 3)
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_cli_page_size_2_with_all(self):
        self.assert_cli_page_size(2)

    def test_cli_page_size_20_with_all(self):
        self.assert_cli_page_size(20)

    def test_cli_page_size_1_with_all(self):
        self.assert_cli_page_size(1)

    def test_invalid_page_and_conflicting_selectors_are_rejected(self):
        with self.assertRaises(ValueError):
            read_status(self.store.path, page=4, page_size=1)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(["status", "--all", "--job-id", "job_done"])

    def test_read_snapshot_works_while_writer_lock_is_held(self):
        with file_lock(self.store.path.with_suffix(".lock")):
            self.assertEqual(read_status(self.store.path)["matching_jobs"], 3)

    def test_module_entrypoint_reads_existing_ledger(self):
        before = self.store.path.read_bytes()
        result = subprocess.run([sys.executable, "-B", "-m", "app.flow", "status", "--ledger", str(self.store.path),
                                 "--job-id", "job_done", "--json"], capture_output=True, text=True,
                                encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["jobs"][0]["job_id"], "job_done")
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_last_state_change_time_is_not_same_state_update_time(self):
        self.store.transition("job_done", JobState.DOWNLOADED, now=NOW + timedelta(seconds=30))
        row = read_status(self.store.path, job_id="job_done")["jobs"][0]
        self.assertEqual(row["last_state_change_at"], NOW.isoformat())
        self.assertNotEqual(row["last_state_change_at"], row["updated_at"])


if __name__ == "__main__":
    unittest.main()
