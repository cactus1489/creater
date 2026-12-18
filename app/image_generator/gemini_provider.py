"""Gemini generateContent adapter contracts. Network execution is unconditionally disabled.

No HTTP client, SDK, credentials stored on instances, transport injection or live switch.
Pure payload/response functions allow offline validation before a future approved transport.
"""

import argparse
import base64
import binascii
import hashlib
import json
import os
from pathlib import Path
import struct
import tempfile
import zlib

from app.identity.authorization import authorize_transfer
from app.identity.store import SubjectStore
from app.image_generator.base import BaseImageProvider, ImageRequest
from app.image_generator.gemini_costs import DIMENSIONS, estimate_job, validate_request, write_estimate
from app.planner.reel_plan import JOBS_ROOT


MAX_IMAGE_BYTES = 32 * 1024 * 1024


def build_payload(request: ImageRequest, references: dict[str, tuple[str, bytes]]) -> dict:
    """Local serialization only. Never resolves filenames or reads original photos.

    Not authorization to send: a future transport must recheck consent and hashes.
    Subject/consent IDs stay local; only prompt and supplied image bytes form API input.
    """
    validate_request(request)
    if set(references) != set(request.reference_image_ids):
        raise ValueError("REFERENCE_PAYLOAD_IDS_MISMATCH")
    parts = [{"text": request.prompt + "\nAvoid: " + request.negative_prompt}]
    total = 0
    for image_id in request.reference_image_ids:
        mime, raw = references[image_id]
        if mime not in ("image/png", "image/jpeg", "image/webp") or not isinstance(raw, bytes) or not raw:
            raise ValueError("INVALID_REFERENCE_PAYLOAD")
        total += len(raw)
        if total > 16 * 1024 * 1024:
            raise ValueError("REFERENCE_PAYLOAD_LOCAL_LIMIT_EXCEEDED")
        parts.append({"inlineData": {"mimeType": mime, "data": base64.b64encode(raw).decode("ascii")}})
    return {"contents": [{"role": "user", "parts": parts}], "generationConfig": {
        "responseModalities": ["TEXT", "IMAGE"], "candidateCount": 1,
        "imageConfig": {"aspectRatio": "9:16", "imageSize": request.output_resolution}}}


def _validate_png(raw: bytes, width: int, height: int) -> None:
    """Bounded structural validation for RGB/RGBA 8-bit non-interlaced PNGs."""
    if len(raw) > MAX_IMAGE_BYTES or raw[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("INVALID_IMAGE_PNG")
    position, header, pixels, ended, idat_ended = 8, None, bytearray(), False, False
    while position + 12 <= len(raw):
        length = struct.unpack(">I", raw[position:position + 4])[0]
        kind = raw[position + 4:position + 8]
        end = position + 8 + length
        if end + 4 > len(raw):
            raise ValueError("INVALID_IMAGE_TRUNCATED")
        data = raw[position + 8:end]
        if struct.unpack(">I", raw[end:end + 4])[0] != zlib.crc32(kind + data):
            raise ValueError("INVALID_IMAGE_CRC")
        if header is None and kind != b"IHDR":
            raise ValueError("INVALID_IMAGE_HEADER")
        if kind == b"IHDR":
            if header is not None or len(data) != 13:
                raise ValueError("INVALID_IMAGE_HEADER")
            header = struct.unpack(">IIBBBBB", data)
            if header[:2] != (width, height) or header[2] != 8 or header[3] not in (2, 6) or header[4:] != (0, 0, 0):
                raise ValueError("INVALID_IMAGE_DIMENSIONS_OR_FORMAT")
        elif kind == b"IDAT":
            if idat_ended:
                raise ValueError("INVALID_IMAGE_CHUNK_ORDER")
            pixels.extend(data)
        elif kind == b"IEND":
            if length or not pixels or end + 4 != len(raw):
                raise ValueError("INVALID_IMAGE_END")
            ended = True
            break
        elif kind[0] & 32 == 0 and kind != b"PLTE":
            raise ValueError("INVALID_IMAGE_UNSUPPORTED_CHUNK")
        if pixels and kind != b"IDAT":
            idat_ended = True
        position = end + 4
    if not ended:
        raise ValueError("INVALID_IMAGE_END")
    stride = width * (3 if header[3] == 2 else 4) + 1
    expected = stride * height
    inflater = zlib.decompressobj()
    try:
        decoded = inflater.decompress(bytes(pixels), expected + 1)
    except zlib.error:
        raise ValueError("INVALID_IMAGE_COMPRESSION") from None
    if (len(decoded) != expected or not inflater.eof or inflater.unused_data or inflater.unconsumed_tail
            or any(decoded[i] > 4 for i in range(0, expected, stride))):
        raise ValueError("INVALID_IMAGE_PIXELS")


def save_response(request: ImageRequest, response: dict | Exception, output: Path, *, http_status: int = 200) -> dict:
    """Validate a supplied API-shaped response locally; never initiates an API call."""
    validate_request(request)
    if isinstance(response, TimeoutError) or http_status in (408, 504):
        raise ValueError("GEMINI_API_TIMEOUT") from None
    if http_status == 429:
        raise ValueError("GEMINI_API_RATE_LIMIT")
    if isinstance(response, Exception) or http_status != 200 or not isinstance(response, dict) or "error" in response:
        raise ValueError("GEMINI_API_ERROR") from None
    try:
        if response.get("promptFeedback", {}).get("blockReason"):
            raise ValueError("GEMINI_RESPONSE_BLOCKED")
        candidates = response["candidates"]
        if len(candidates) != 1 or candidates[0].get("finishReason") != "STOP":
            raise ValueError("GEMINI_RESPONSE_BLOCKED_OR_INCOMPLETE")
        images = [part["inlineData"] for part in candidates[0]["content"]["parts"]
                  if "inlineData" in part and not part.get("thought", False)]
        if len(images) != 1 or images[0]["mimeType"] != "image/png":
            raise ValueError("GEMINI_RESPONSE_REQUIRES_ONE_PNG")
        encoded = images[0]["data"]
        if not isinstance(encoded, str) or len(encoded) > (MAX_IMAGE_BYTES + 2) // 3 * 4:
            raise ValueError("GEMINI_RESPONSE_INVALID_IMAGE_SIZE")
        raw = base64.b64decode(encoded, validate=True)
    except (KeyError, TypeError, AttributeError, binascii.Error):
        raise ValueError("GEMINI_RESPONSE_INVALID") from None
    _validate_png(raw, request.width, request.height)
    output = output.resolve()
    if not output.is_relative_to(JOBS_ROOT.resolve()) or output.suffix.lower() != ".png":
        raise ValueError("IMAGE_OUTPUT_REQUIRES_JOBS_PNG")
    if output.exists():
        raise FileExistsError("IMAGE_OUTPUT_EXISTS")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".gemini-", dir=output.parent) as directory:
        temporary = Path(directory) / "validated.png"
        temporary.write_bytes(raw)
        os.link(temporary, output)
    return {"scene_id": request.scene_id, "provider": "gemini", "model": request.model,
            "sha256": hashlib.sha256(raw).hexdigest(), "width": request.width, "height": request.height,
            "source": "supplied_response_not_a_live_call", "external_api_used": False}


class GeminiImageProvider(BaseImageProvider):
    name = "gemini"
    mode = "api_disabled"
    uses_network = True  # Declared service capability: existing pipeline rejects it.

    def __init__(self, *, store: SubjectStore | None = None, requests=None,
                 budget_usd: str = "0", input_tokens: int = 0, output_text_tokens: int = 0):
        self.store = store if store is not None else SubjectStore()
        self.requests = tuple(requests or ())
        self.budget_usd = budget_usd
        self.input_tokens = input_tokens
        self.output_text_tokens = output_text_tokens

    def generate(self, request: ImageRequest, output: Path) -> None:
        validate_request(request)
        if not os.environ.get("GEMINI_API_KEY", "").strip():
            raise ValueError("GEMINI_API_KEY_MISSING")
        permission = authorize_transfer(self.store, request.subject_id, request.reference_set_id,
                                        request.consent_id, "google_gemini", "reference_image_generation")
        if not set(request.reference_image_ids).issubset(permission["selected_image_ids"]):
            raise PermissionError("REFERENCE_IDS_NOT_SELECTED")
        if request not in self.requests:
            raise ValueError("REQUEST_NOT_IN_JOB")
        estimate_job(list(self.requests), self.budget_usd, self.input_tokens, self.output_text_tokens)
        # No reference byte loading, HTTP transport or enable flag exists in this stage.
        raise PermissionError("EXTERNAL_PROVIDER_EXECUTION_DISABLED")


def main() -> int:
    parser = argparse.ArgumentParser(description="Gemini 오프라인 작업 견적만 저장합니다. API 호출 없음.")
    parser.add_argument("--script", type=Path, required=True)
    parser.add_argument("--subject-id", required=True)
    parser.add_argument("--reference-set-id", required=True)
    parser.add_argument("--consent-id", required=True)
    parser.add_argument("--reference-image-id", action="append", required=True)
    parser.add_argument("--model", default="gemini-3.1-flash-image")
    parser.add_argument("--resolution", default="1K", choices=DIMENSIONS)
    parser.add_argument("--budget-usd", required=True)
    parser.add_argument("--input-tokens-per-scene", type=int, required=True)
    parser.add_argument("--output-text-tokens-per-scene", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    from app.editor.script_reel import load_script
    from app.image_generator.prompt_builder import build_prompts
    try:
        plan, _ = load_script(args.script)
        prompts = build_prompts(plan)
        width, height = DIMENSIONS[args.resolution]
        requests = [ImageRequest(scene["scene_id"], scene["prompt"], scene["negative_prompt"], width, height,
            args.subject_id, args.reference_set_id, args.consent_id, reference_image_ids=tuple(args.reference_image_id),
            model=args.model, output_resolution=args.resolution) for scene in prompts["scenes"]]
        report = estimate_job(requests, args.budget_usd, args.input_tokens_per_scene, args.output_text_tokens_per_scene)
        write_estimate(report, args.output)
    except (OSError, ValueError, KeyError):
        print("오류: 견적 입력·예산·출력 경로를 확인하세요. 기존 파일은 덮어쓰지 않습니다.")
        return 1
    print(json.dumps({key: report[key] for key in ("mode", "estimated_total_usd", "external_api_used")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
