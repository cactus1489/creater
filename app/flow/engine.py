"""One bounded local tick. Exact fake adapter only; no unattended external execution."""

import argparse
from datetime import datetime, timezone, timedelta
import hashlib
import json
from pathlib import Path

from app.editor.local_reel import PROJECT_ROOT
from app.flow.models import ACTIVE, JobState, TaskSpec, GenerationSettings, timestamp
from app.flow.policy import DailyLimits, RunApproval, PriceRule, PolicyBlocked, check_backend, reserve
from app.flow.state_store import StateStore, StoreBusy
from app.flow.fake_adapter import FakeFlowAdapter


KST = timezone(timedelta(hours=9))


class FlowEngine:
    def __init__(self, store: StateStore, adapter, *, rules: list[PriceRule], limits: DailyLimits,
                 clock=None):
        self.store, self.adapter = store, adapter
        self.rules, self.limits = tuple(rules), limits
        self.clock = clock if clock is not None else lambda: datetime.now(timezone.utc)

    def _move(self, job_id, state, code=None):
        def change(jobs):
            jobs[job_id].move(state, self.clock(), code)
            return jobs[job_id]
        return self.store.update(change)

    def _reserve(self, job_id, approval):
        def prepare(jobs):
            job, now = jobs[job_id], self.clock()
            try:
                row = reserve(job.task, approval, jobs, self.rules, self.limits,
                              now.astimezone(KST).date().isoformat(), job.attempts + 1)
            except PolicyBlocked as error:
                job.move(JobState.BLOCKED, now, str(error))
                return job
            job.attempts += 1
            job.operation_key = hashlib.sha256(f"{job.task.input_key}:{job.attempts}".encode()).hexdigest()
            job.cost_records.append(row)
            job.submitted_at = timestamp(now)
            job.move(JobState.SUBMITTED, now)
            return job
        return self.store.update(prepare)

    def _poll(self, job_id):
        job = self.store.get(job_id)
        try:
            result = self.adapter.get_generation_status(job.operation_key)
        except Exception:
            result = None
        def save(jobs):
            current, now = jobs[job_id], self.clock()
            row = current.cost_records[-1]
            if result is None or result.status == "unknown":
                row["status"] = "uncertain"
                current.move(JobState.SUBMITTED_UNKNOWN, now, "GENERATION_STATUS_UNKNOWN")
            elif result.status == "generating":
                current.move(JobState.GENERATING, now)
            elif result.status == "completed" and result.asset_id:
                current.asset_id, current.generated_at = result.asset_id, timestamp(now)
                row.update(status="spent", actual_credits=row["estimated_credits"])
                current.move(JobState.COMPLETED, now)
            elif result.status == "failed":
                row["status"] = "uncertain"  # No assumed refund, even for a confirmed failed generation.
                current.move(JobState.FAILED, now, "GENERATION_FAILED")
            else:
                row["status"] = "uncertain"
                current.move(JobState.SUBMITTED_UNKNOWN, now, "INVALID_GENERATION_STATUS")
            return current
        return self.store.update(save)

    def tick(self, job_id: str, approval: RunApproval, *, retry_failed=False, retry_blocked=False):
        with self.store.job_lock(job_id):
            job = self.store.get(job_id)
            if job.state in (JobState.DOWNLOADED, JobState.REVIEWED):
                return job
            try:
                check_backend(self.adapter, job.task)
            except PolicyBlocked as error:
                return self._move(job_id, JobState.BLOCKED, str(error))
            if job.state == JobState.FAILED and not retry_failed:
                return job
            if job.state == JobState.BLOCKED and not retry_blocked:
                return job
            if not self.adapter.check_login():
                return self._move(job_id, JobState.NEEDS_LOGIN, "LOGIN_REQUIRED")
            if not self.adapter.check_project(job.task.project_id):
                return self._move(job_id, JobState.BLOCKED, "PROJECT_NOT_FOUND")
            if job.state == JobState.NEEDS_LOGIN:
                restored = JobState.COMPLETED if job.asset_id else JobState.SUBMITTED_UNKNOWN if job.operation_key else JobState.READY
                job = self._move(job_id, restored)
            if job.state in (JobState.PENDING, JobState.BLOCKED, JobState.FAILED):
                def prepare(jobs):
                    current = jobs[job_id]
                    current.operation_key, current.asset_id = None, None
                    current.move(JobState.READY, self.clock())
                    return current
                job = self.store.update(prepare)
            if job.state == JobState.READY:
                job = self._reserve(job_id, approval)
                if job.state == JobState.BLOCKED:
                    return job
                try:
                    self.adapter.register_references(job.task.reference_hashes)
                    submit = self.adapter.generate_image if job.task.settings.kind == "image" else self.adapter.generate_video
                    receipt = submit(job.task, job.operation_key)
                    if receipt.operation_key != job.operation_key:
                        raise ValueError("SUBMISSION_RECEIPT_MISMATCH")
                except Exception:
                    # Once persisted as submitted, exceptions never trigger another generation.
                    return self._move(job_id, JobState.SUBMITTED_UNKNOWN, "SUBMISSION_OUTCOME_UNKNOWN")
            if job.state in ACTIVE:
                job = self._poll(job_id)
            if job.state == JobState.COMPLETED:
                destination = self.store.directory / "downloads" / f"{job_id}.fake_artifact.json"
                try:
                    result = self.adapter.download(job.asset_id, destination)
                except Exception:
                    return self._move(job_id, JobState.COMPLETED, "DOWNLOAD_FAILED")
                def downloaded(jobs):
                    current = jobs[job_id]
                    current.result_file_path = result.relative_to(PROJECT_ROOT).as_posix()
                    current.downloaded_at = timestamp(self.clock())
                    current.move(JobState.DOWNLOADED, self.clock())
                    return current
                return self.store.update(downloaded)
            return job


def main():
    parser = argparse.ArgumentParser(description="개인 자료 없는 로컬 Flow 가짜 실행. 브라우저·생성·과금 없음.")
    parser.add_argument("--demo", action="store_true", required=True)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--scenario", choices=sorted(FakeFlowAdapter.SCENARIOS - {"crash_after_submit"}), default="normal")
    args = parser.parse_args()
    now = datetime.now(timezone.utc)
    store = StateStore(args.directory / "state")
    task = TaskSpec("demo_image", now.astimezone(KST).date().isoformat(), 1, "a" * 64, ("b" * 64,), GenerationSettings("fake-image-v1", "image"))
    approval = RunApproval(task.input_key, True, True, True, "google_flow", ("reference_upload", "image_generation"), "synthetic_only")
    adapter = FakeFlowAdapter(args.directory / "backend", scenario=args.scenario)
    engine = FlowEngine(store, adapter, rules=[PriceRule("fake-image-v1", "image", "2", source="synthetic_fixture")], limits=DailyLimits(1, "2"))
    try:
        if not store.path.exists():
            store.register(task, now=now)
        elif store.get(task.job_id).task != task:
            raise ValueError("DEMO_CONTEXT_CHANGED_USE_NEW_DIRECTORY")
        job = engine.tick(task.job_id, approval)
    except (OSError, ValueError, StoreBusy):
        print("로컬 가짜 실행 실패: 상태 경로·잠금·입력·예산을 확인하세요.")
        return 1
    print(json.dumps({"mode": "fake_only", "state": job.state.value, "attempts": job.attempts,
                      "result_file_path": job.result_file_path, "error": job.error,
                      "real_generations": 0, "network_used": False}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
