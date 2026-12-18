"""Fail-closed permissions and virtual-credit reservations. No real consent writer."""

from dataclasses import asdict, dataclass
from decimal import Decimal

from app.flow.models import ACTIVE, JobState, TaskSpec, positive_decimal


class PolicyBlocked(ValueError):
    pass


@dataclass(frozen=True)
class RunApproval:
    job_key: str = ""
    references_reviewed: bool = False
    upload_consent_approved: bool = False
    generation_approved: bool = False
    service: str = ""
    purposes: tuple[str, ...] = ()
    scope: str = "none"
    revoked: bool = False

    def __post_init__(self):
        if (any(type(value) is not bool for value in (self.references_reviewed, self.upload_consent_approved,
                                                     self.generation_approved, self.revoked))
                or not isinstance(self.purposes, tuple)
                or any(not isinstance(value, str) or not value for value in self.purposes)
                or len(set(self.purposes)) != len(self.purposes)
                or not isinstance(self.job_key, str) or not isinstance(self.service, str)
                or self.scope not in ("none", "synthetic_only")):
            raise ValueError("INVALID_APPROVAL_SNAPSHOT")


@dataclass(frozen=True)
class DailyLimits:
    max_generations: int
    max_credits: str
    max_in_flight: int = 1

    def __post_init__(self):
        if type(self.max_generations) is not int or self.max_generations < 1 or type(self.max_in_flight) is not int or self.max_in_flight < 1:
            raise ValueError("INVALID_DAILY_LIMITS")
        positive_decimal(self.max_credits)


@dataclass(frozen=True)
class PriceRule:
    model: str
    kind: str
    credits: str
    basis: str = "per_output"
    unit: str = "FLOW_CREDIT"
    resolutions: tuple[str, ...] = ("1K",)
    aspect_ratios: tuple[str, ...] = ("9:16",)
    durations: tuple[int, ...] = ()
    max_outputs: int = 4
    source: str = ""

    def __post_init__(self):
        positive_decimal(self.credits)
        if (not isinstance(self.source, str) or not self.source or not isinstance(self.model, str) or not self.model
                or self.kind not in ("image", "video") or self.basis not in ("per_output", "per_second")
                or type(self.max_outputs) is not int or self.max_outputs < 1
                or not isinstance(self.resolutions, tuple) or not self.resolutions
                or any(not isinstance(value, str) or not value for value in self.resolutions)
                or not isinstance(self.aspect_ratios, tuple) or not self.aspect_ratios
                or any(not isinstance(value, str) or not value for value in self.aspect_ratios)
                or not isinstance(self.durations, tuple)
                or any(type(value) is not int or value < 1 for value in self.durations)):
            raise ValueError("VALID_PRICE_SOURCE_REQUIRED")

    def quote(self, task: TaskSpec):
        settings = task.settings
        if (self.unit != "FLOW_CREDIT" or self.model != settings.model or self.kind != settings.kind
                or settings.resolution not in self.resolutions or settings.aspect_ratio not in self.aspect_ratios
                or settings.outputs > self.max_outputs):
            raise PolicyBlocked("PRICE_SETTINGS_OR_UNIT_UNKNOWN")
        if settings.kind == "video" and settings.duration_seconds not in self.durations:
            raise PolicyBlocked("VIDEO_DURATION_PRICE_UNKNOWN")
        if self.basis == "per_second" and settings.kind != "video":
            raise PolicyBlocked("PRICE_BASIS_INVALID")
        return positive_decimal(self.credits) * settings.outputs * (settings.duration_seconds if self.basis == "per_second" else 1)


def check_backend(adapter, task: TaskSpec):
    from app.flow.fake_adapter import FakeFlowAdapter
    if type(adapter) is not FakeFlowAdapter:
        raise PolicyBlocked("LIVE_FLOW_DISABLED")
    if task.contains_personal_media:
        raise PolicyBlocked("PERSONAL_MEDIA_DISABLED")


def check_permissions(task: TaskSpec, approval: RunApproval):
    if approval.references_reviewed is not True:
        raise PolicyBlocked("REFERENCE_REVIEW_REQUIRED")
    if approval.upload_consent_approved is not True:
        raise PolicyBlocked("UPLOAD_CONSENT_REQUIRED")
    if approval.generation_approved is not True:
        raise PolicyBlocked("GENERATION_APPROVAL_REQUIRED")
    if (approval.scope != "synthetic_only" or approval.job_key != task.input_key or approval.revoked is not False
            or approval.service != "google_flow" or "reference_upload" not in approval.purposes
            or f"{task.settings.kind}_generation" not in approval.purposes):
        raise PolicyBlocked("APPROVAL_SCOPE_OR_SERVICE_MISMATCH")


def reserve(task, approval, jobs, rules, limits, accounting_date, attempt):
    check_permissions(task, approval)
    if any(job.task.job_id != task.job_id and job.task.input_key == task.input_key for job in jobs.values()):
        raise PolicyBlocked("DUPLICATE_INPUT")
    active = sum(job.state in ACTIVE or (job.state == JobState.NEEDS_LOGIN and job.operation_key is not None and job.asset_id is None)
                 for job in jobs.values() if job.task.job_id != task.job_id)
    if active >= limits.max_in_flight:
        raise PolicyBlocked("JOB_IN_PROGRESS")
    matching = [rule for rule in rules if rule.model == task.settings.model and rule.kind == task.settings.kind]
    if len(matching) != 1:
        raise PolicyBlocked("COST_INFORMATION_REQUIRED")
    rule = matching[0]
    estimate = rule.quote(task)
    used, outputs = Decimal(0), 0
    for job in jobs.values():
        for row in job.cost_records:
            if row["accounting_date"] == accounting_date:
                used += max(positive_decimal(row["estimated_credits"]),
                            positive_decimal(row["actual_credits"]) if row["actual_credits"] is not None else Decimal(0))
                outputs += row["outputs"]
    if outputs + task.settings.outputs > limits.max_generations:
        raise PolicyBlocked("DAILY_GENERATION_LIMIT")
    if used + estimate > positive_decimal(limits.max_credits):
        raise PolicyBlocked("DAILY_BUDGET_EXCEEDED")
    return {"attempt": attempt, "accounting_date": accounting_date, "outputs": task.settings.outputs,
            "estimated_credits": str(estimate), "actual_credits": None, "status": "reserved",
            "simulation": True, "unit": "FLOW_CREDIT", "rate_snapshot": asdict(rule)}
