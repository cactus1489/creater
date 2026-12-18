"""Offline USD estimates, not billing guarantees. No token-count API calls."""

from decimal import Decimal, InvalidOperation
import json
from pathlib import Path

from app.image_generator.base import ImageRequest
from app.identity.store import identifier
from app.planner.reel_plan import JOBS_ROOT


PRICING_SOURCE = "https://ai.google.dev/gemini-api/docs/pricing"
PRICING_CHECKED = "2026-12-02"
# Standard tier, USD per million input/text-output tokens and per output image.
RATES = {
    "gemini-3.1-flash-image": ("0.50", "3", {"1K": "0.067", "2K": "0.101", "4K": "0.151"}),
    "gemini-3-pro-image": ("2", "12", {"1K": "0.134", "2K": "0.134", "4K": "0.240"}),
}
DIMENSIONS = {"1K": (768, 1376), "2K": (1536, 2752), "4K": (3072, 5504)}


def validate_request(request: ImageRequest) -> None:
    if (request.model not in RATES or request.output_resolution not in DIMENSIONS
            or type(request.scene_id) is not int or request.scene_id < 1
            or not isinstance(request.prompt, str) or not request.prompt.strip()
            or not isinstance(request.negative_prompt, str)
            or type(request.allow_hair_change) is not bool):
        raise ValueError("INVALID_GEMINI_REQUEST_MODEL_OR_RESOLUTION")
    if (request.width, request.height) != DIMENSIONS[request.output_resolution]:
        raise ValueError("GEMINI_OUTPUT_DIMENSIONS_MISMATCH")
    for value in (request.subject_id, request.reference_set_id, request.consent_id):
        identifier(value)
    refs = request.reference_image_ids
    if not isinstance(refs, tuple) or not refs or len(refs) > 14:
        raise ValueError("REFERENCE_IMAGE_IDS_REQUIRED_MAX_14")
    for image_id in refs:
        identifier(image_id)
    if len(set(refs)) != len(refs):
        raise ValueError("DUPLICATE_REFERENCE_IMAGE_IDS")


def estimate_job(requests: list[ImageRequest], budget_usd: str, input_tokens: int,
                 output_text_tokens: int) -> dict:
    try:
        budget = Decimal(budget_usd)
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("INVALID_BUDGET") from None
    if (not budget.is_finite() or budget <= 0 or not requests
            or type(input_tokens) is not int or input_tokens < 1
            or type(output_text_tokens) is not int or output_text_tokens < 1):
        raise ValueError("INVALID_BUDGET_OR_TOKEN_ESTIMATE")
    scenes, seen, total = [], set(), Decimal(0)
    for request in requests:
        validate_request(request)
        if request.scene_id in seen:
            raise ValueError("DUPLICATE_SCENE_ID")
        seen.add(request.scene_id)
        input_rate, text_rate, image_rates = RATES[request.model]
        cost = (Decimal(input_rate) * input_tokens / 1000000
                + Decimal(text_rate) * output_text_tokens / 1000000
                + Decimal(image_rates[request.output_resolution]))
        total += cost
        scenes.append({"scene_id": request.scene_id, "subject_id": request.subject_id,
                       "reference_set_id": request.reference_set_id, "consent_id": request.consent_id,
                       "reference_image_ids": list(request.reference_image_ids), "model": request.model,
                       "output_resolution": request.output_resolution, "width": request.width, "height": request.height,
                       "input_tokens_estimate_including_references": input_tokens,
                       "output_text_and_thinking_tokens_reserved": output_text_tokens,
                       "input_usd_per_million": input_rate, "text_output_usd_per_million": text_rate,
                       "output_image_usd": image_rates[request.output_resolution],
                       "estimated_usd": format(cost, ".6f")})
    if total > budget:
        raise ValueError("JOB_BUDGET_EXCEEDED")
    return {"schema_version": 1, "provider": "gemini", "mode": "offline_estimate", "currency": "USD",
            "pricing_source": PRICING_SOURCE, "pricing_checked": PRICING_CHECKED, "pricing_tier": "standard",
            "estimate_basis": "caller_supplied_tokens_not_measured_no_tools_one_image_per_scene_no_retries",
            "actual_cost_usd": None, "external_api_used": False, "external_execution_enabled": False,
            "consent_checked": False, "reference_ids_checked": False,
            "budget_usd": str(budget), "estimated_total_usd": format(total, ".6f"), "scenes": scenes}


def write_estimate(report: dict, output: Path) -> None:
    output = output.resolve()
    if (not output.is_relative_to(JOBS_ROOT.resolve()) or output.suffix != ".json"):
        raise ValueError("ESTIMATE_OUTPUT_REQUIRES_JOBS_JSON")
    raw = (json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as stream:
        stream.write(raw)
