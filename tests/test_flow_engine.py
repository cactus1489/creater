"""Local Flow simulation tests: no personal media, credentials, browser or network."""

from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.flow.models import TaskSpec, GenerationSettings, JobState
from app.flow.policy import RunApproval, DailyLimits, PriceRule
from app.flow.state_store import StateStore, StoreBusy
from app.flow.fake_adapter import FakeFlowAdapter, SimulatedCrash
from app.flow.engine import FlowEngine
from app.image_generator.base import ImageRequest
from app.planner.reel_plan import JOBS_ROOT


NOW = datetime(2026, 12, 2, tzinfo=timezone.utc)


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.calls = []
        def forbidden(*args, **kwargs):
            self.calls.append(True)
            raise AssertionError("NETWORK_FORBIDDEN")
        for name in ("socket.socket", "socket.create_connection", "socket.getaddrinfo", "urllib.request.urlopen"):
            self.stack.enter_context(patch(name, side_effect=forbidden))
        self.temp = tempfile.TemporaryDirectory(dir=JOBS_ROOT)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = StateStore(self.root / "state")
        self.adapter = FakeFlowAdapter(self.root / "backend")
        self.rule = PriceRule("fake-image-v1", "image", "2", source="synthetic_fixture")
        self.limits = DailyLimits(4, "10")
        self.task = TaskSpec("job_one", "2026-12-02", 1, "a" * 64, ("b" * 64,),
                             GenerationSettings("fake-image-v1", "image"))
        self.store.register(self.task, now=NOW)

    def tearDown(self):
        self.assertEqual(self.calls, [])

    def approval(self, task=None, **changes):
        task = task or self.task
        base = RunApproval(task.input_key, references_reviewed=True, upload_consent_approved=True,
                           generation_approved=True, service="google_flow",
                           purposes=("reference_upload", "image_generation"), scope="synthetic_only")
        return replace(base, **changes)

    def engine(self, adapter=None, rules=None, limits=None):
        return FlowEngine(self.store, adapter or self.adapter, rules=[self.rule] if rules is None else rules,
                          limits=limits or self.limits, clock=lambda: NOW)

    def test_duplicate_id_and_input_are_rejected_even_on_different_date(self):
        for task in (self.task, replace(self.task, job_id="job_two", work_date="2026-12-03", scene_id=2)):
            with self.assertRaises(ValueError):
                self.store.register(task, now=NOW)
        self.assertEqual(len(self.store.list_unfinished()), 1)

    def test_job_state_roundtrip_and_invalid_transition(self):
        self.store.transition("job_one", JobState.READY, now=NOW)
        recovered = StateStore(self.root / "state").get("job_one")
        self.assertEqual(recovered.state, JobState.READY)
        self.assertEqual(recovered.task, self.task)
        with self.assertRaises(ValueError):
            self.store.transition("job_one", JobState.REVIEWED, now=NOW)

    def test_expired_login_stops_before_submission(self):
        adapter = FakeFlowAdapter(self.root / "backend", scenario="needs_login")
        job = self.engine(adapter).tick("job_one", self.approval())
        self.assertEqual(job.state, JobState.NEEDS_LOGIN)
        self.assertEqual(job.attempts, 0)
        self.assertEqual(adapter.stats()["generated"], 0)
        job = self.engine().tick("job_one", self.approval())
        self.assertEqual(job.state, JobState.DOWNLOADED)

    def test_missing_upload_consent_blocks_even_if_photo_reviewed(self):
        job = self.engine().tick("job_one", self.approval(upload_consent_approved=False))
        self.assertEqual(job.state, JobState.BLOCKED)
        self.assertEqual(job.error["code"], "UPLOAD_CONSENT_REQUIRED")
        self.assertEqual(self.adapter.stats()["generated"], 0)

    def test_missing_generation_approval_blocks(self):
        job = self.engine().tick("job_one", self.approval(generation_approved=False))
        self.assertEqual(job.error["code"], "GENERATION_APPROVAL_REQUIRED")
        self.assertEqual(job.attempts, 0)

    def test_wrong_service_purpose_revocation_or_job_scope_blocks(self):
        for changes in ({"service": "other_service"}, {"purposes": ("reference_upload",)},
                        {"revoked": True}, {"job_key": "c" * 64}):
            with self.subTest(changes=changes):
                job = self.engine().tick("job_one", self.approval(**changes), retry_blocked=True)
                self.assertEqual(job.state, JobState.BLOCKED)
                self.assertEqual(job.attempts, 0)

    def test_missing_price_or_invalid_currency_never_means_zero(self):
        for rules in ([], [replace(self.rule, unit="KRW")]):
            job = self.engine(rules=rules).tick("job_one", self.approval(), retry_blocked=True)
            self.assertEqual(job.state, JobState.BLOCKED)
            self.assertEqual(job.cost_records, [])
        for amount in ("0", "-1", "NaN", "Infinity"):
            with self.assertRaises(ValueError):
                PriceRule("fake", "image", amount, source="synthetic_fixture")

    def test_budget_excess_blocks_before_adapter_generation(self):
        job = self.engine(limits=DailyLimits(4, "1")).tick("job_one", self.approval())
        self.assertEqual(job.error["code"], "DAILY_BUDGET_EXCEEDED")
        self.assertEqual(self.adapter.stats()["generated"], 0)

    def test_output_count_counts_towards_daily_generation_cap(self):
        task = replace(self.task, job_id="job_outputs", prompt_hash="d" * 64,
                       settings=replace(self.task.settings, outputs=3))
        self.store.register(task, now=NOW)
        job = self.engine(limits=DailyLimits(2, "20")).tick(task.job_id, self.approval(task))
        self.assertEqual(job.error["code"], "DAILY_GENERATION_LIMIT")

    def test_reserved_unknown_cost_counts_and_other_inflight_is_blocked(self):
        unknown = FakeFlowAdapter(self.root / "backend", scenario="unknown")
        self.assertEqual(self.engine(unknown).tick("job_one", self.approval()).state, JobState.SUBMITTED_UNKNOWN)
        task = replace(self.task, job_id="job_two", prompt_hash="d" * 64)
        self.store.register(task, now=NOW)
        job = self.engine().tick("job_two", self.approval(task))
        self.assertEqual(job.error["code"], "JOB_IN_PROGRESS")
        job = self.engine(limits=DailyLimits(4, "3", max_in_flight=2)).tick("job_two", self.approval(task), retry_blocked=True)
        self.assertEqual(job.error["code"], "DAILY_BUDGET_EXCEEDED")

    def test_unknown_submission_is_never_resubmitted(self):
        adapter = FakeFlowAdapter(self.root / "backend", scenario="unknown")
        engine = self.engine(adapter)
        for _ in range(3):
            self.assertEqual(engine.tick("job_one", self.approval(), retry_failed=True).state, JobState.SUBMITTED_UNKNOWN)
        self.assertEqual(self.store.get("job_one").attempts, 1)
        self.assertEqual(adapter.stats()["generated"], 1)

    def test_crash_after_submit_recovers_by_lookup_without_new_generation(self):
        crashing = FakeFlowAdapter(self.root / "backend", scenario="crash_after_submit")
        with self.assertRaises(SimulatedCrash):
            self.engine(crashing).tick("job_one", self.approval())
        self.assertEqual(self.store.get("job_one").state, JobState.SUBMITTED)
        adapter = FakeFlowAdapter(self.root / "backend")
        job = self.engine(adapter).tick("job_one", self.approval())
        self.assertEqual(job.state, JobState.DOWNLOADED)
        self.assertEqual(adapter.stats()["generated"], 1)
        self.assertEqual(job.attempts, 1)

    def test_download_failure_reuses_existing_asset_after_restart(self):
        adapter = FakeFlowAdapter(self.root / "backend", scenario="download_failed")
        first = self.engine(adapter).tick("job_one", self.approval())
        self.assertEqual(first.state, JobState.COMPLETED)
        self.assertEqual(first.error["code"], "DOWNLOAD_FAILED")
        recovered = self.engine(FakeFlowAdapter(self.root / "backend")).tick("job_one", self.approval())
        self.assertEqual(recovered.asset_id, first.asset_id)
        self.assertEqual(recovered.state, JobState.DOWNLOADED)
        self.assertEqual(adapter.stats()["generated"], 1)

    def test_delayed_generation_resumes_without_new_submission(self):
        adapter = FakeFlowAdapter(self.root / "backend", scenario="delayed")
        engine = self.engine(adapter)
        self.assertEqual(engine.tick("job_one", self.approval()).state, JobState.GENERATING)
        self.assertEqual(engine.tick("job_one", self.approval()).state, JobState.DOWNLOADED)
        self.assertEqual(adapter.stats()["generated"], 1)

    def test_failed_generation_needs_explicit_retry_and_keeps_cost(self):
        adapter = FakeFlowAdapter(self.root / "backend", scenario="generation_failed")
        engine = self.engine(adapter)
        self.assertEqual(engine.tick("job_one", self.approval()).state, JobState.FAILED)
        engine.tick("job_one", self.approval())
        self.assertEqual(adapter.stats()["generated"], 1)
        self.assertEqual(len(self.store.list_failed()), 1)
        recovered = self.engine(limits=DailyLimits(4, "3")).tick("job_one", self.approval(), retry_failed=True)
        self.assertEqual(recovered.error["code"], "DAILY_BUDGET_EXCEEDED")
        self.assertEqual(adapter.stats()["generated"], 1)

    def test_normal_fake_flow_writes_only_metadata_then_user_reviews(self):
        job = self.engine().tick("job_one", self.approval())
        self.assertEqual(job.state, JobState.DOWNLOADED)
        path = PROJECT_PATH(job.result_file_path)
        artifact = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(artifact["not_media"])
        self.assertEqual(path.suffix, ".json")
        self.assertIsNotNone(job.generated_at)
        self.assertIsNotNone(job.downloaded_at)
        self.assertEqual(job.cost_records[0]["actual_credits"], "2")
        with self.assertRaises(ValueError):
            self.store.review("job_one", user_confirmed=False, now=NOW)
        self.store.review("job_one", user_confirmed=True, now=NOW)
        self.assertEqual(self.store.get("job_one").state, JobState.REVIEWED)

    def test_fake_adapter_deduplicates_same_operation_key(self):
        self.adapter.generate_image(self.task, "same_operation")
        self.adapter.generate_image(self.task, "same_operation")
        self.assertEqual(self.adapter.stats()["generated"], 1)

    def test_actual_adapter_and_personal_media_are_always_blocked(self):
        class RealAdapter:
            def check_login(self): raise AssertionError("MUST_NOT_CALL")
        job = self.engine(RealAdapter()).tick("job_one", self.approval())
        self.assertEqual(job.error["code"], "LIVE_FLOW_DISABLED")
        personal = replace(self.task, job_id="personal_job", prompt_hash="d" * 64, contains_personal_media=True)
        self.store.register(personal, now=NOW)
        job = self.engine().tick(personal.job_id, self.approval(personal))
        self.assertEqual(job.error["code"], "PERSONAL_MEDIA_DISABLED")

    def test_atomic_replace_failure_preserves_old_ledger(self):
        before = self.store.path.read_bytes()
        with patch("app.flow.state_store.os.replace", side_effect=OSError("fixture failure")), self.assertRaises(OSError):
            self.store.transition("job_one", JobState.READY, now=NOW)
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(self.store.get("job_one").state, JobState.PENDING)

    def test_job_lock_prevents_parallel_execution_and_releases(self):
        with self.store.job_lock("job_one"):
            with self.assertRaises(StoreBusy):
                self.engine().tick("job_one", self.approval())
        self.assertEqual(self.engine().tick("job_one", self.approval()).state, JobState.DOWNLOADED)

    def test_corrupt_json_fails_closed_and_is_not_replaced(self):
        self.store.path.write_text("invalid JSON fixture", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.store.get("job_one")
        self.assertEqual(self.store.path.read_text(encoding="utf-8"), "invalid JSON fixture")

    def test_video_price_uses_duration_and_outputs(self):
        task = replace(self.task, job_id="video_job", prompt_hash="e" * 64,
            settings=GenerationSettings("fake-video-v1", "video", outputs=2, duration_seconds=4))
        self.store.register(task, now=NOW)
        rule = PriceRule("fake-video-v1", "video", "1", basis="per_second", durations=(4, 6, 8), source="synthetic_fixture")
        approval = self.approval(task, purposes=("reference_upload", "video_generation"))
        job = self.engine(rules=[rule], limits=DailyLimits(4, "8")).tick(task.job_id, approval)
        self.assertEqual(job.cost_records[0]["estimated_credits"], "8")
        self.assertEqual(job.state, JobState.DOWNLOADED)

    def test_invalid_settings_and_unsupported_price_resolution_block(self):
        for outputs in (0, -1, True):
            with self.assertRaises(ValueError):
                GenerationSettings("fake-image-v1", "image", outputs=outputs)
        with self.assertRaises(ValueError):
            GenerationSettings("fake-video-v1", "video", duration_seconds=0)
        job = self.engine(rules=[replace(self.rule, resolutions=("2K",))]).tick("job_one", self.approval())
        self.assertEqual(job.state, JobState.BLOCKED)

    def test_existing_image_request_can_be_converted_without_media_access(self):
        request = ImageRequest(2, "local prompt", "no text", reference_image_ids=("real_01",),
                               model="fake-image-v1", output_resolution="1K")
        task = TaskSpec.from_image_request(request, job_id="converted", work_date="2026-12-02", reference_hashes=("b" * 64,))
        self.assertEqual(task.prompt_hash, hashlib.sha256(b"local prompt\nno text").hexdigest())
        self.assertEqual(task.scene_id, 2)

    def test_permission_types_and_price_shape_cannot_bypass_validation(self):
        with self.assertRaises(ValueError):
            self.approval(purposes="reference_upload image_generation")
        with self.assertRaises(ValueError):
            replace(self.rule, max_outputs=True)

    def test_submitted_state_requires_persisted_operation_and_reservation(self):
        self.store.transition("job_one", JobState.READY, now=NOW)
        with self.assertRaises(ValueError):
            self.store.transition("job_one", JobState.SUBMITTED, now=NOW)
        self.assertEqual(self.store.get("job_one").state, JobState.READY)

    def test_os_lock_is_released_after_process_exits_abruptly(self):
        import subprocess
        import sys
        code = "from pathlib import Path; import os,sys; from app.flow.state_store import file_lock; lock=file_lock(Path(sys.argv[1])); lock.__enter__(); os._exit(0)"
        result = subprocess.run([sys.executable, "-B", "-c", code,
                                 str(self.store.directory / "job_locks/job_one.lock")], capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0)
        with self.store.job_lock("job_one"):
            self.assertEqual(self.store.get("job_one").state, JobState.PENDING)

    def test_parallel_jobs_cannot_reserve_more_than_daily_budget(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        task = replace(self.task, job_id="job_two", prompt_hash="d" * 64)
        self.store.register(task, now=NOW)
        barrier = Barrier(2)
        def run(spec):
            barrier.wait(timeout=10)
            try:
                return self.engine(limits=DailyLimits(4, "2", max_in_flight=2)).tick(spec.job_id, self.approval(spec))
            except StoreBusy:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(run, (self.task, task)))
        for spec in (self.task, task):
            self.engine(limits=DailyLimits(4, "2", max_in_flight=2)).tick(spec.job_id, self.approval(spec))
        states = [self.store.get(spec.job_id).state for spec in (self.task, task)]
        self.assertEqual(states.count(JobState.DOWNLOADED), 1)
        self.assertEqual(states.count(JobState.BLOCKED), 1)
        self.assertEqual(self.adapter.stats()["generated"], 1)

    def test_work_date_cannot_move_cost_out_of_current_accounting_day(self):
        self.engine().tick("job_one", self.approval())
        task = replace(self.task, job_id="past_date", work_date="2025-01-01", prompt_hash="d" * 64)
        self.store.register(task, now=NOW)
        job = self.engine(limits=DailyLimits(4, "2")).tick(task.job_id, self.approval(task))
        self.assertEqual(job.error["code"], "DAILY_BUDGET_EXCEEDED")

    def test_review_inflight_slot_is_kept_while_login_is_expired(self):
        delayed = FakeFlowAdapter(self.root / "backend", scenario="delayed")
        self.assertEqual(self.engine(delayed).tick("job_one", self.approval()).state, JobState.GENERATING)
        expired = FakeFlowAdapter(self.root / "backend", scenario="needs_login")
        self.assertEqual(self.engine(expired).tick("job_one", self.approval()).state, JobState.NEEDS_LOGIN)
        task = replace(self.task, job_id="job_two", prompt_hash="d" * 64)
        self.store.register(task, now=NOW)
        job = self.engine().tick(task.job_id, self.approval(task))
        self.assertEqual(job.state, JobState.BLOCKED)
        self.assertEqual(job.error["code"], "JOB_IN_PROGRESS")

    def test_review_download_write_interruption_leaves_no_partial_final_file(self):
        destination = self.store.directory / "downloads/job_one.fake_artifact.json"
        original_open = Path.open
        class BrokenWrite:
            def __init__(self, stream): self.stream = stream
            def __enter__(self): return self
            def __exit__(self, *args): self.stream.close()
            def write(self, raw):
                self.stream.write(raw[:4])
                raise OSError("simulated interrupted artifact write")
        def interrupted(path, mode="r", *args, **kwargs):
            stream = original_open(path, mode, *args, **kwargs)
            if "b" in mode and ("w" in mode or "x" in mode) and path.is_relative_to(destination.parent):
                return BrokenWrite(stream)
            return stream
        with patch.object(Path, "open", interrupted):
            job = self.engine().tick("job_one", self.approval())
        self.assertEqual(job.state, JobState.COMPLETED)
        self.assertFalse(destination.exists())
        recovered = self.engine().tick("job_one", self.approval())
        self.assertEqual(recovered.state, JobState.DOWNLOADED)
        self.assertEqual(self.adapter.stats()["generated"], 1)


def PROJECT_PATH(value):
    from app.editor.local_reel import PROJECT_ROOT
    return PROJECT_ROOT / value


if __name__ == "__main__":
    unittest.main()
