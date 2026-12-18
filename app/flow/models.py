"""Hash-only tasks and persisted execution state. No media paths as inputs."""

from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from enum import Enum
import hashlib
import json
import re

from app.identity.store import identifier
from app.image_generator.base import ImageRequest


class JobState(str, Enum):
    PENDING = "pending"
    READY = "ready"
    SUBMITTED = "submitted"
    SUBMITTED_UNKNOWN = "submitted_unknown"
    GENERATING = "generating"
    COMPLETED = "completed"
    DOWNLOADED = "downloaded"
    REVIEWED = "reviewed"
    FAILED = "failed"
    NEEDS_LOGIN = "needs_login"
    BLOCKED = "blocked"


ACTIVE = {JobState.SUBMITTED, JobState.SUBMITTED_UNKNOWN, JobState.GENERATING}
TRANSITIONS = {
    JobState.PENDING: {JobState.READY, JobState.NEEDS_LOGIN, JobState.BLOCKED},
    JobState.READY: {JobState.SUBMITTED, JobState.NEEDS_LOGIN, JobState.BLOCKED},
    JobState.SUBMITTED: {JobState.GENERATING, JobState.SUBMITTED_UNKNOWN, JobState.COMPLETED, JobState.FAILED, JobState.NEEDS_LOGIN},
    JobState.SUBMITTED_UNKNOWN: {JobState.GENERATING, JobState.COMPLETED, JobState.FAILED, JobState.NEEDS_LOGIN},
    JobState.GENERATING: {JobState.COMPLETED, JobState.SUBMITTED_UNKNOWN, JobState.FAILED, JobState.NEEDS_LOGIN},
    JobState.COMPLETED: {JobState.DOWNLOADED, JobState.NEEDS_LOGIN},
    JobState.DOWNLOADED: {JobState.REVIEWED}, JobState.REVIEWED: set(),
    JobState.FAILED: {JobState.READY, JobState.NEEDS_LOGIN},
    JobState.NEEDS_LOGIN: {JobState.READY, JobState.SUBMITTED_UNKNOWN, JobState.COMPLETED, JobState.BLOCKED},
    JobState.BLOCKED: {JobState.READY, JobState.NEEDS_LOGIN},
}


def timestamp(now: datetime) -> str:
    if now.tzinfo is None:
        raise ValueError("AWARE_TIMESTAMP_REQUIRED")
    return now.astimezone(timezone.utc).isoformat()


def positive_decimal(value) -> Decimal:
    if isinstance(value, bool):
        raise ValueError("POSITIVE_FINITE_AMOUNT_REQUIRED")
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("POSITIVE_FINITE_AMOUNT_REQUIRED") from None
    if not amount.is_finite() or amount <= 0:
        raise ValueError("POSITIVE_FINITE_AMOUNT_REQUIRED")
    return amount


@dataclass(frozen=True)
class GenerationSettings:
    model: str
    kind: str
    outputs: int = 1
    resolution: str = "1K"
    aspect_ratio: str = "9:16"
    duration_seconds: int | None = None

    def __post_init__(self):
        if (not isinstance(self.model, str) or not self.model.strip() or self.kind not in ("image", "video")
                or type(self.outputs) is not int or not 1 <= self.outputs <= 4
                or not isinstance(self.resolution, str) or not self.resolution
                or not isinstance(self.aspect_ratio, str) or not self.aspect_ratio):
            raise ValueError("INVALID_GENERATION_SETTINGS")
        if self.kind == "video":
            if type(self.duration_seconds) is not int or not 1 <= self.duration_seconds <= 60:
                raise ValueError("VALID_VIDEO_DURATION_REQUIRED")
        elif self.duration_seconds is not None:
            raise ValueError("IMAGE_DURATION_NOT_ALLOWED")


@dataclass(frozen=True)
class TaskSpec:
    job_id: str
    work_date: str
    scene_id: int
    prompt_hash: str
    reference_hashes: tuple[str, ...]
    settings: GenerationSettings
    project_id: str = "fake_project"
    contains_personal_media: bool = False

    def __post_init__(self):
        identifier(self.job_id)
        identifier(self.project_id)
        if date.fromisoformat(self.work_date).isoformat() != self.work_date:
            raise ValueError("INVALID_WORK_DATE")
        if (type(self.scene_id) is not int or self.scene_id < 1
                or not isinstance(self.reference_hashes, tuple) or not self.reference_hashes
                or not isinstance(self.settings, GenerationSettings) or type(self.contains_personal_media) is not bool):
            raise ValueError("INVALID_FLOW_TASK")
        for digest in (self.prompt_hash, *self.reference_hashes):
            if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
                raise ValueError("SHA256_REQUIRED")

    @property
    def input_key(self) -> str:
        # Date/job/scene labels cannot be used to pay for the same input twice.
        data = {"project_id": self.project_id, "prompt_hash": self.prompt_hash,
                "reference_hashes": self.reference_hashes, "settings": asdict(self.settings)}
        return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    @classmethod
    def from_image_request(cls, request: ImageRequest, *, job_id: str, work_date: str,
                           reference_hashes: tuple[str, ...]):
        if len(reference_hashes) != len(request.reference_image_ids):
            raise ValueError("REFERENCE_HASH_COUNT_MISMATCH")
        digest = hashlib.sha256((request.prompt + "\n" + request.negative_prompt).encode("utf-8")).hexdigest()
        return cls(job_id, work_date, request.scene_id, digest, reference_hashes,
                   GenerationSettings(request.model, "image", resolution=request.output_resolution,
                                      aspect_ratio=request.aspect_ratio), contains_personal_media=True)


@dataclass
class Job:
    task: TaskSpec
    state: JobState = JobState.PENDING
    attempts: int = 0
    operation_key: str | None = None
    asset_id: str | None = None
    result_file_path: str | None = None
    error: dict | None = None
    cost_records: list[dict] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""
    submitted_at: str | None = None
    generated_at: str | None = None
    downloaded_at: str | None = None

    def move(self, state: JobState, now: datetime, code: str | None = None):
        state = JobState(state)
        if state != self.state and state not in TRANSITIONS[self.state]:
            raise ValueError("INVALID_STATE_TRANSITION")
        if code is not None and re.fullmatch(r"[A-Z0-9_]+", code) is None:
            raise ValueError("SAFE_ERROR_CODE_REQUIRED")
        self.state, self.updated_at = state, timestamp(now)
        self.error = {"code": code, "at": self.updated_at} if code else None
        self.events.append({"state": state.value, "at": self.updated_at, "code": code})

    def to_dict(self):
        data = asdict(self)
        data["state"] = self.state.value
        return data

    @classmethod
    def from_dict(cls, data: dict):
        raw = dict(data)
        task = dict(raw.pop("task"))
        task["settings"] = GenerationSettings(**task["settings"])
        task["reference_hashes"] = tuple(task["reference_hashes"])
        raw["state"] = JobState(raw["state"])
        job = cls(TaskSpec(**task), **raw)
        if type(job.attempts) is not int or job.attempts < 0 or not isinstance(job.cost_records, list):
            raise ValueError("INVALID_JOB_RECORD")
        if job.attempts != len(job.cost_records):
            raise ValueError("INVALID_JOB_RESERVATION_COUNT")
        for index, row in enumerate(job.cost_records, start=1):
            positive_decimal(row["estimated_credits"])
            if row["actual_credits"] is not None:
                positive_decimal(row["actual_credits"])
            date.fromisoformat(row["accounting_date"])
            if (type(row["outputs"]) is not int or row["outputs"] != job.task.settings.outputs
                    or row["status"] not in ("reserved", "uncertain", "spent")
                    or row.get("attempt") != index or row.get("simulation") is not True or row.get("unit") != "FLOW_CREDIT"):
                raise ValueError("INVALID_COST_RECORD")
        submitted_states = ACTIVE | {JobState.COMPLETED, JobState.DOWNLOADED, JobState.REVIEWED}
        if job.state in submitted_states and (not job.operation_key or job.attempts < 1 or not job.submitted_at):
            raise ValueError("SUBMITTED_STATE_REQUIRES_OPERATION_AND_RESERVATION")
        if job.state in {JobState.COMPLETED, JobState.DOWNLOADED, JobState.REVIEWED} and (not job.asset_id or not job.generated_at):
            raise ValueError("COMPLETED_STATE_REQUIRES_ASSET")
        if job.state in {JobState.DOWNLOADED, JobState.REVIEWED} and (not job.result_file_path or not job.downloaded_at):
            raise ValueError("DOWNLOADED_STATE_REQUIRES_ARTIFACT")
        return job
