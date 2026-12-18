"""Offline-only FlowAdapter boundary with durable, non-repeating submissions.

This is intentionally NOT enabled in FlowEngine/policy/CLI. Its separate
receipt ledger is not a Flow billing ledger. No live port, upload, browser
library, credential lookup, URL or network transport is implemented here.
"""

from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
import time

from app.editor.local_reel import resolve_tool, run_tool
from app.flow.adapter import FlowAdapter, Submission, GenerationResult, SubmissionUnknown, DownloadFailed
from app.flow.browser_port import BrowserPort, BrowserBlocked, BrowserNeedsLogin, RemoteOperation, RemoteAsset
from app.flow.models import TaskSpec
from app.flow.state_store import JSONLedger, jobs_path, file_lock
from app.identity.store import identifier


@dataclass(frozen=True)
class DownloadPolicy:
    """This phase accepts PNG images only, at explicitly expected dimensions."""
    width: int
    height: int
    max_bytes: int = 32 * 1024 * 1024

    def __post_init__(self):
        if (any(type(value) is not int or value <= 0 for value in (self.width, self.height, self.max_bytes))
                or self.width * self.height > 16_777_216 or self.max_bytes > 32 * 1024 * 1024):
            raise ValueError("INVALID_DOWNLOAD_POLICY")


def _key(value):
    if not isinstance(value, str) or re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value) is None:
        raise ValueError("INVALID_OPERATION_KEY")
    return value


class BrowserFlowAdapter(FlowAdapter):
    def __init__(self, port: BrowserPort, directory: Path, *, download_policy: DownloadPolicy,
                 ffmpeg: str = "ffmpeg", ffprobe: str | None = None,
                 clock=None, wait_timeout_seconds: float = 180):
        if not isinstance(port, BrowserPort) or port.offline is not True:
            raise BrowserBlocked("LIVE_BROWSER_DISABLED")
        if (not isinstance(download_policy, DownloadPolicy) or isinstance(wait_timeout_seconds, bool)
                or not math.isfinite(wait_timeout_seconds) or wait_timeout_seconds <= 0):
            raise ValueError("INVALID_BROWSER_CONFIGURATION")
        self.port, self.directory = port, jobs_path(directory)
        self.policy, self.ffmpeg, self.ffprobe = download_policy, ffmpeg, ffprobe
        self.clock = clock or time.time
        self.timeout = wait_timeout_seconds
        self.closed = False
        self.ledger = JSONLedger(self.directory / "browser_receipts.json",
                                 {"schema_version": 1, "offline": True, "operations": {}})

    def _offline(self):
        if self.port.offline is not True:
            raise BrowserBlocked("LIVE_BROWSER_DISABLED")

    def _rows(self, data):
        if data.get("offline") is not True or not isinstance(data.get("operations"), dict):
            raise ValueError("BROWSER_RECEIPTS_CORRUPT")
        rows = data["operations"]
        try:
            for key, row in rows.items():
                _key(key)
                if (not isinstance(row, dict) or row["operation_key"] != key
                        or re.fullmatch(r"[0-9a-f]{64}", row["input_key"]) is None
                        or row["state"] not in {"submitted", "submitted_unknown", "generating", "completed",
                                                "downloaded", "download_failed", "failed", "needs_login", "blocked"}
                        or not isinstance(row["started_at"], (float, int)) or not math.isfinite(row["started_at"])):
                    raise ValueError()
                identifier(row["project_id"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("BROWSER_RECEIPTS_CORRUPT") from None
        return rows

    def inspect(self, operation_key: str) -> dict:
        """Separate offline receipt, not a real account/billing status."""
        key = _key(operation_key)
        rows = self._rows(self.ledger.read())
        if key not in rows:
            raise ValueError("BROWSER_OPERATION_NOT_FOUND")
        return rows[key]

    def operation_lock_path(self, operation_key: str) -> Path:
        return self.directory / "operation_locks" / (_key(operation_key) + ".lock")

    def _set(self, key, **changes):
        def save(data):
            row = self._rows(data)[key]
            row.update(changes)
            return row
        return self.ledger.update(save)

    def check_login(self):
        self._offline()
        try:
            return (not self.closed and self.port.session_active() is True
                    and self.port.is_logged_in() is True)
        except Exception:
            return False

    def check_project(self, project_id):
        identifier(project_id)
        self._offline()
        return self.check_login() and self.port.project_exists(project_id) is True

    def _ready(self, project_id):
        self._offline()
        try:
            if self.closed or self.port.session_active() is not True:
                raise BrowserBlocked("SESSION_UNAVAILABLE")
            if self.port.is_logged_in() is not True:
                raise BrowserNeedsLogin("LOGIN_REQUIRED")
            if self.port.project_exists(project_id) is not True:
                raise BrowserBlocked("PROJECT_NOT_FOUND")
        except BrowserBlocked:
            raise
        except Exception:
            raise BrowserBlocked("BROWSER_PREFLIGHT_FAILED") from None

    def register_references(self, reference_hashes):
        # There is no reference upload capability in this phase, even offline.
        raise BrowserBlocked("REFERENCE_UPLOAD_DISABLED")

    def _unknown(self, key, code):
        self._set(key, state="submitted_unknown", error=code, manual_review_required=True)
        return GenerationResult("unknown")

    def _accept(self, key, row, remote):
        if (not isinstance(remote, RemoteOperation) or remote.operation_key != key
                or remote.input_key != row["input_key"] or remote.project_id != row["project_id"]
                or not isinstance(remote.remote_job_id, str) or not remote.remote_job_id
                or (row.get("remote_job_id") and remote.remote_job_id != row["remote_job_id"])
                or (row.get("asset_id") and remote.asset_id != row["asset_id"])):
            return self._unknown(key, "REMOTE_IDENTITY_UNCONFIRMED")
        if remote.status not in {"submitted", "generating", "completed", "failed"}:
            return self._unknown(key, "REMOTE_STATUS_UNKNOWN")
        if remote.status == "completed" and (not isinstance(remote.asset_id, str) or not remote.asset_id):
            return self._unknown(key, "REMOTE_ASSET_UNIDENTIFIED")
        self._set(key, remote_job_id=remote.remote_job_id)
        if remote.status in {"submitted", "generating"} and self.clock() - row["started_at"] >= self.timeout:
            return self._unknown(key, "GENERATION_WAIT_TIMEOUT")
        state = remote.status
        # Preview IDs on pending/failed operations are not completed assets.
        asset_id = remote.asset_id if state == "completed" else None
        self._set(key, state=state, asset_id=asset_id, error=None, manual_review_required=False)
        return GenerationResult("generating" if state == "submitted" else state, asset_id)

    def _reconcile(self, key, row):
        try:
            self._ready(row["project_id"])
        except BrowserNeedsLogin:
            self._set(key, state="needs_login", error="LOGIN_REQUIRED")
            raise
        except BrowserBlocked:
            self._set(key, state="blocked", error="BROWSER_UNAVAILABLE")
            raise
        # A verified completed asset is immutable. Downloads recheck its identity.
        if row["state"] in {"completed", "downloaded", "download_failed"} and row.get("asset_id"):
            return GenerationResult("completed", row["asset_id"])
        try:
            remote = (self.port.get_operation(row["remote_job_id"]) if row.get("remote_job_id")
                      else self.port.find_operation(row["project_id"], key, row["input_key"]))
        except Exception:
            return self._unknown(key, "REMOTE_LOOKUP_FAILED")
        return self._accept(key, row, remote)

    def _generate(self, task, operation_key, kind):
        self._offline()
        if not isinstance(task, TaskSpec) or task.contains_personal_media:
            raise BrowserBlocked("PERSONAL_MEDIA_DISABLED")
        if task.settings.kind != kind or kind != "image" or task.settings.outputs != 1:
            raise BrowserBlocked("ONLY_SINGLE_OFFLINE_IMAGE_SUPPORTED")
        key = _key(operation_key)
        with file_lock(self.operation_lock_path(key)):
            self._ready(task.project_id)
            def intent(data):
                rows = self._rows(data)
                if key in rows:
                    if rows[key]["input_key"] != task.input_key:
                        raise ValueError("OPERATION_KEY_INPUT_MISMATCH")
                    return False, rows[key]
                if any(row["input_key"] == task.input_key for row in rows.values()):
                    raise ValueError("DUPLICATE_BROWSER_INPUT")
                row = {"operation_key": key, "input_key": task.input_key, "project_id": task.project_id,
                       "state": "submitted_unknown", "remote_job_id": None, "asset_id": None,
                       "started_at": self.clock(), "manual_review_required": True,
                       "error": "SUBMISSION_INTENT_RECORDED", "artifact": None}
                rows[key] = row
                return True, row
            created, row = self.ledger.update(intent)
            if not created:
                result = self._reconcile(key, row)
            else:
                try:
                    remote = self.port.submit(task, key)
                except Exception:
                    self._unknown(key, "SUBMISSION_OUTCOME_UNKNOWN")
                    raise SubmissionUnknown("SUBMISSION_OUTCOME_UNKNOWN_MANUAL_REVIEW") from None
                result = self._accept(key, row, remote)
            if result.status == "unknown":
                raise SubmissionUnknown("SUBMISSION_OUTCOME_UNKNOWN_MANUAL_REVIEW")
            return Submission(key)

    def generate_image(self, task, operation_key):
        return self._generate(task, operation_key, "image")

    def generate_video(self, task, operation_key):
        raise BrowserBlocked("OFFLINE_VIDEO_DISABLED")

    def get_generation_status(self, operation_key):
        self._offline()
        key = _key(operation_key)
        with file_lock(self.operation_lock_path(key)):
            return self._reconcile(key, self.inspect(key))

    def _verify(self, path):
        if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= self.policy.max_bytes:
            raise ValueError("INVALID_DOWNLOAD_SIZE")
        raw = path.read_bytes()
        if len(raw) > self.policy.max_bytes or raw[:8] != b"\x89PNG\r\n\x1a\n":
            raise ValueError("INVALID_DOWNLOAD_FORMAT")
        ffmpeg = resolve_tool(str(self.ffmpeg))
        sibling = ffmpeg.with_name("ffprobe" + ffmpeg.suffix)
        ffprobe = resolve_tool(str(self.ffprobe or (sibling if sibling.is_file() else "ffprobe")))
        probe = json.loads(run_tool([str(ffprobe), "-v", "error", "-protocol_whitelist", "file,pipe",
                                     "-f", "png_pipe", "-show_streams", "-of", "json", str(path)]))
        streams = probe.get("streams", [])
        if (len(streams) != 1 or streams[0].get("codec_type") != "video"
                or streams[0].get("codec_name") != "png"
                or (streams[0].get("width"), streams[0].get("height")) != (self.policy.width, self.policy.height)):
            raise ValueError("INVALID_DOWNLOAD_DIMENSIONS")
        run_tool([str(ffmpeg), "-v", "error", "-xerror", "-nostdin", "-protocol_whitelist", "file,pipe",
                  "-f", "png_pipe", "-i", str(path), "-map", "0:v:0", "-f", "null", "-"])
        return {"sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw),
                "width": self.policy.width, "height": self.policy.height, "media_type": "image/png",
                "decoded": True, "offline": True}

    def download(self, asset_id, destination):
        self._offline()
        matches = [(key, row) for key, row in self._rows(self.ledger.read()).items()
                   if row.get("asset_id") == asset_id and asset_id]
        if len(matches) != 1:
            raise DownloadFailed("REMOTE_ASSET_UNIDENTIFIED")
        key = matches[0][0]
        destination = jobs_path(destination)
        if destination.suffix.lower() != ".png":
            raise ValueError("PNG_DOWNLOAD_REQUIRED")
        with file_lock(self.operation_lock_path(key)):
            row = self.inspect(key)
            if (row["state"] not in {"completed", "download_failed", "downloaded"}
                    or row["manual_review_required"] is not False):
                raise DownloadFailed("REMOTE_ASSET_NOT_COMPLETED")
            self._ready(row["project_id"])
            artifact = row.get("artifact")
            if artifact and artifact["path"] != str(destination):
                raise ValueError("ARTIFACT_DESTINATION_CHANGED")
            if destination.exists():
                if not artifact:
                    raise FileExistsError("EXISTING_DOWNLOAD_PROTECTED")
                try:
                    verified = self._verify(destination)
                    if any(verified[name] != artifact[name] for name in verified):
                        raise ValueError()
                except Exception:
                    raise ValueError("ARTIFACT_CHANGED") from None
                self._set(key, state="downloaded", error=None)
                return destination
            try:
                asset = self.port.get_asset(asset_id)
                if (not isinstance(asset, RemoteAsset) or asset.asset_id != asset_id
                        or asset.remote_job_id != row["remote_job_id"] or asset.media_type != "image/png"):
                    raise ValueError("REMOTE_ASSET_MISMATCH")
                destination.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(prefix=".offline-browser-download-", dir=destination.parent) as scratch:
                    temporary = Path(scratch) / "fixture.png"
                    self.port.download(asset, temporary)
                    verified = self._verify(temporary)
                    if artifact and any(verified[name] != artifact[name] for name in verified):
                        raise ValueError("ARTIFACT_CHANGED")
                    # Save evidence BEFORE publishing, so interrupted state writes
                    # can adopt only these exact bytes without a second download.
                    self._set(key, artifact={"path": str(destination), **verified})
                    os.link(temporary, destination)
                self._set(key, state="downloaded", error=None)
            except Exception:
                self._set(key, state="download_failed", error="DOWNLOAD_FAILED")
                raise DownloadFailed("DOWNLOAD_FAILED") from None
            return destination

    def close(self):
        self._offline()
        self.closed = True
        self.port.close()
