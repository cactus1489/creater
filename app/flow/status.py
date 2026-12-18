"""Read-only terminal/JSON reporting of existing local Flow ledgers."""

import argparse
from collections import Counter
from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path
import sys
import unicodedata

from app.flow.models import JobState, positive_decimal
from app.flow.policy import PriceRule
from app.flow.state_store import StateStore, jobs_path
from app.identity.store import identifier
from app.planner.reel_plan import JOBS_ROOT


DEFAULT_LEDGER = JOBS_ROOT / "flow_local_demo/state/flow_state.json"
ERRORS = {
    "FLOW_LEDGER_NOT_FOUND": "ledger 파일이 없습니다. 기존 ledger 경로를 --ledger로 지정하세요.",
    "FLOW_LEDGER_CORRUPT": "ledger JSON 또는 저장 구조가 손상됐거나 지원하지 않는 형식입니다.",
    "FLOW_LEDGER_READ_FAILED": "ledger를 읽을 수 없습니다. 읽기 권한과 파일 상태를 확인하세요.",
    "FLOW_JOB_NOT_FOUND": "지정한 작업 ID가 ledger에 없습니다.",
    "INVALID_JOB_ID": "작업 ID 형식이 올바르지 않습니다.",
    "INVALID_LEDGER_PATH": "ledger는 프로젝트 jobs/ 내부의 JSON 파일이어야 합니다.",
    "STATUS_PAGE_OUT_OF_RANGE": "조회 페이지 또는 페이지 크기가 범위를 벗어났습니다.",
}


def _amount(value: Decimal) -> str:
    return format(value, "f")


def _rate_confirmed(row, task) -> bool:
    try:
        values = dict(row["rate_snapshot"])
        for name in ("resolutions", "aspect_ratios", "durations"):
            if name in values:
                values[name] = tuple(values[name])
        rule = PriceRule(**values)
        return rule.quote(task) == positive_decimal(row["estimated_credits"])
    except (KeyError, TypeError, ValueError):
        return False


def _costs(job) -> dict:
    rows = job.cost_records
    estimated, actual, reserved, budget_counted = Decimal(0), Decimal(0), Decimal(0), Decimal(0)
    actual_count = 0
    for row in rows:
        estimate = positive_decimal(row["estimated_credits"])
        consumed = positive_decimal(row["actual_credits"]) if row["actual_credits"] is not None else Decimal(0)
        estimated += estimate
        actual += consumed
        actual_count += row["actual_credits"] is not None
        budget_counted += max(estimate, consumed)
        if row["status"] in ("reserved", "uncertain") or row["actual_credits"] is None:
            reserved += max(estimate - consumed, Decimal(0))
    rate_confirmed = bool(rows) and all(_rate_confirmed(row, job.task) for row in rows)
    return {"estimated_credits": _amount(estimated) if rate_confirmed else None,
            "recorded_estimated_credits": _amount(estimated) if rows else None,
            "actual_credits": _amount(actual) if rows and actual_count == len(rows) else None,
            "recorded_actual_credits": _amount(actual) if actual_count else None,
            "unconfirmed_reserved_credits": _amount(reserved),
            "budget_counted_credits": _amount(budget_counted),
            "pricing_status": "recorded_simulation_rate" if rate_confirmed else "unconfirmed"}


def _time(value, *, optional=False):
    if value is None and optional:
        return None
    if not isinstance(value, str):
        raise ValueError("FLOW_LEDGER_CORRUPT")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("FLOW_LEDGER_CORRUPT") from None
    if parsed.tzinfo is None:
        raise ValueError("FLOW_LEDGER_CORRUPT")
    return value


def _row(job):
    last_changed = _time(job.created_at)
    previous = JobState.PENDING.value
    if not isinstance(job.events, list):
        raise ValueError("FLOW_LEDGER_CORRUPT")
    for event in job.events:
        if not isinstance(event, dict) or event.get("state") not in {state.value for state in JobState}:
            raise ValueError("FLOW_LEDGER_CORRUPT")
        when = _time(event.get("at"))
        if event["state"] != previous:
            last_changed = when
            previous = event["state"]
    download_status = "not_started"
    if job.downloaded_at is not None:
        _time(job.downloaded_at)
        download_status = "downloaded"
    elif isinstance(job.error, dict) and job.error.get("code") == "DOWNLOAD_FAILED":
        download_status = "failed"
    elif job.asset_id:
        download_status = "pending"
    return {"job_id": job.task.job_id, "state": job.state.value,
            "purpose": f"{job.task.settings.kind}_generation", "purpose_basis": "generation_settings",
            "service": "fake_flow", "service_basis": "simulation_ledger_not_remote_service", "simulation": True,
            "created_at": _time(job.created_at), "submitted_at": _time(job.submitted_at, optional=True),
            "last_state_change_at": last_changed, "updated_at": _time(job.updated_at),
            "attempts": job.attempts, "download_status": download_status,
            "unit": "FLOW_CREDIT", **_costs(job)}


def read_status(ledger: Path, *, job_id: str | None = None, page: int = 1, page_size: int = 20):
    if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= 100:
        raise ValueError("STATUS_PAGE_OUT_OF_RANGE")
    try:
        path = jobs_path(ledger)
    except ValueError:
        raise ValueError("INVALID_LEDGER_PATH") from None
    jobs = StateStore(path.parent).read_snapshot(path)
    total_jobs = len(jobs)
    if job_id is not None:
        try:
            identifier(job_id)
        except ValueError:
            raise ValueError("INVALID_JOB_ID") from None
        if job_id not in jobs:
            raise ValueError("FLOW_JOB_NOT_FOUND")
        jobs = {job_id: jobs[job_id]}
    # Validate and summarize the whole selection, not just the displayed page.
    rows = [_row(jobs[key]) for key in sorted(jobs)]
    total_pages = max(1, (len(rows) + page_size - 1) // page_size)
    if page > total_pages:
        raise ValueError("STATUS_PAGE_OUT_OF_RANGE")
    return {"mode": "read_only_status", "ledger": path.relative_to(JOBS_ROOT.parent).as_posix(),
            "simulation": True, "unit": "FLOW_CREDIT", "total_jobs": total_jobs, "matching_jobs": len(rows),
            "page": page, "page_size": page_size, "total_pages": total_pages,
            "state_summary": dict(Counter(row["state"] for row in rows)),
            "submitted_unknown_job_ids": [row["job_id"] for row in rows if row["state"] == "submitted_unknown"],
            "jobs": rows[(page - 1) * page_size:page * page_size]}


def _width(value):
    return sum(0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in "WF" else 1 for char in value)


def _table(headers, rows):
    rows = [[str(cell) for cell in row] for row in rows]
    widths = [max([_width(header), *[_width(row[index]) for row in rows]]) for index, header in enumerate(headers)]
    def line(row):
        return " | ".join(cell + " " * (widths[index] - _width(cell)) for index, cell in enumerate(row))
    return "\n".join([line(headers), "-+-".join("-" * width for width in widths), *[line(row) for row in rows]])


def _cost_cell(row, name):
    value = row[name]
    if value is not None:
        return value
    recorded = row.get("recorded_" + name)
    return "미확인" if recorded is None else f"미확인(기록 {recorded})"


def render_status(report):
    output = [f"ledger: {report['ledger']}", "읽기 전용 | 가짜 실행 | 단위: FLOW_CREDIT (실제 계정 소비액 아님)",
              f"작업 {report['matching_jobs']}개 | 페이지 {report['page']}/{report['total_pages']} | 페이지 크기 {report['page_size']}",
              "상태별 요약: " + (", ".join(f"{state}={count}" for state, count in report["state_summary"].items()) or "작업 없음")]
    unknown = report["submitted_unknown_job_ids"]
    if unknown:
        output.append("불명확 제출 (submitted_unknown / 자동 재생성 금지): " + ", ".join(unknown))
    rows = report["jobs"]
    if rows:
        output.append(_table(["작업 ID", "상태", "시도", "다운로드", "예상", "기록 소비", "미확정 예약"],
            [[row["job_id"], row["state"], row["attempts"], row["download_status"],
              _cost_cell(row, "estimated_credits"), _cost_cell(row, "actual_credits"), row["unconfirmed_reserved_credits"]] for row in rows]))
        output.append(_table(["작업 ID", "목적(설정 기준)", "서비스", "생성 요청 시각", "마지막 상태 변경 시각"],
            [[row["job_id"], row["purpose"], row["service"], row["submitted_at"] or "미제출", row["last_state_change_at"]] for row in rows]))
        output.append("미확인은 0이 아닙니다. 단가 근거/소비 기록이 없으면 미확인으로 표시합니다.")
    return "\n\n".join(output)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m app.flow", description="로컬 Flow ledger 읽기 전용 조회")
    commands = parser.add_subparsers(dest="command", required=True)
    status = commands.add_parser("status", help="작업 상태와 기록 비용 조회")
    selection = status.add_mutually_exclusive_group()
    selection.add_argument("--job-id")
    selection.add_argument("--all", action="store_true")
    status.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER)
    status.add_argument("--json", action="store_true")
    status.add_argument("--page", type=int, default=1)
    status.add_argument("--page-size", type=int, default=20)
    args = parser.parse_args(argv)
    try:
        report = read_status(args.ledger, job_id=args.job_id, page=args.page, page_size=args.page_size)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        code = str(error) if isinstance(error, ValueError) and str(error) in ERRORS else "FLOW_LEDGER_CORRUPT"
        if args.json:
            print(json.dumps({"error": {"code": code, "message": ERRORS[code]}}, ensure_ascii=False))
        else:
            print(f"오류 [{code}]: {ERRORS[code]}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else render_status(report))
    return 0
