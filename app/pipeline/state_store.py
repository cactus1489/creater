"""Read-only snapshots and locked atomic state; artifacts are never overwritten."""

import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from app.editor.local_reel import OUTPUT_ROOT, PROJECT_ROOT
from app.flow.state_store import StateStore, atomic_json, file_lock
from app.identity.store import identifier
from app.planner.reel_plan import JOBS_ROOT
from app.pipeline.models import STAGES, STATUSES, Blocked, digest, validate_config


RUNS_ROOT = JOBS_ROOT / "pipeline"
RENDERS_ROOT = OUTPUT_ROOT / "pipeline"


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def publish_json(path, document):
    raw = (json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        if path.read_bytes() != raw:
            raise Blocked("PIPELINE_IMMUTABLE_FILE_CHANGED")
        return
    with tempfile.TemporaryDirectory(prefix=".publish-", dir=path.parent) as directory:
        temporary = Path(directory) / "document.json"
        with temporary.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)


class PipelineStore:
    def __init__(self, run_id):
        identifier(run_id)
        self.run_id = run_id
        self.root = (RUNS_ROOT / run_id).resolve()
        self.output = (RENDERS_ROOT / run_id).resolve()
        self.flow_root = (RUNS_ROOT / "_flow").resolve()
        if (not RUNS_ROOT.resolve().is_relative_to(JOBS_ROOT.resolve())
                or not RENDERS_ROOT.resolve().is_relative_to(OUTPUT_ROOT.resolve())
                or not self.root.is_relative_to(RUNS_ROOT.resolve())
                or not self.output.is_relative_to(RENDERS_ROOT.resolve())
                or not self.flow_root.is_relative_to(RUNS_ROOT.resolve())
                or self.root != RUNS_ROOT.resolve() / run_id
                or self.output != RENDERS_ROOT.resolve() / run_id):
            raise ValueError("PIPELINE_STORAGE_OUTSIDE_PROJECT")
        self.path = self.child("pipeline_state.json")
        self.lock = self.child(".pipeline.lock")
        self.flow_store = StateStore(self.flow_root / "state")

    def locked(self):
        return file_lock(self.lock)

    def child(self, relative):
        path = (self.root / relative).resolve()
        if not path.is_relative_to(self.root) or path == self.root:
            raise Blocked("PIPELINE_ARTIFACT_PATH_INVALID")
        return path

    def flow_registration_lock(self):
        return file_lock(self.flow_root / "registration.lock")

    def artifact_path(self, value):
        if not isinstance(value, str):
            raise Blocked("PIPELINE_ARTIFACT_PATH_INVALID")
        path = Path(value)
        path = (path if path.is_absolute() else PROJECT_ROOT / path).resolve()
        allowed = (self.root, self.output, self.flow_root / "state/downloads")
        if not any(path.is_relative_to(base) and path != base for base in allowed):
            raise Blocked("PIPELINE_ARTIFACT_PATH_INVALID")
        return path

    def relative(self, path):
        return self.artifact_path(str(path)).relative_to(PROJECT_ROOT).as_posix()

    def capture(self, paths):
        return [{"path": self.relative(p), "sha256": file_hash(self.artifact_path(str(p)))} for p in paths]

    def check_outputs(self, outputs):
        if not isinstance(outputs, list):
            raise Blocked("PIPELINE_OUTPUTS_INVALID")
        for row in outputs:
            if (not isinstance(row, dict) or set(row) != {"path", "sha256"}
                    or not isinstance(row["sha256"], str) or re.fullmatch(r"[a-f0-9]{64}", row["sha256"]) is None):
                raise Blocked("PIPELINE_OUTPUTS_INVALID")
            path = self.artifact_path(row["path"])
            if not path.is_file() or file_hash(path) != row["sha256"]:
                raise Blocked("PIPELINE_ARTIFACT_CHANGED")

    def read(self):
        if not self.path.is_file():
            raise ValueError("PIPELINE_STATE_NOT_FOUND")
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            validate_config(data["config"])
            expected_fields = {"schema_version", "config", "config_hash", "mode", "status", "created_at",
                               "updated_at", "error", "final_video", "steps"}
            if "audio" in data["config"] or 'effects' in data['config']:
                expected_fields.add("audio_validation")
            if (set(data) != expected_fields
                    or type(data["schema_version"]) is not int or data["schema_version"] != 1
                    or data["mode"] != "local-mock" or data["status"] not in STATUSES
                    or data["config"]["run_id"] != self.run_id or data["config_hash"] != digest(data["config"])
                    or set(data["steps"]) != set(STAGES)):
                raise ValueError()
            if "audio_validation" in data and data["audio_validation"] is not None and not isinstance(data["audio_validation"], dict):
                raise ValueError()
            for row in data["steps"].values():
                if (set(row) != {"status", "attempts", "input_hash", "outputs", "work", "started_at", "finished_at", "error"}
                        or row["status"] not in STATUSES or type(row["attempts"]) is not int or row["attempts"] < 0
                        or (row["input_hash"] is not None and (not isinstance(row["input_hash"], str)
                            or re.fullmatch(r"[a-f0-9]{64}", row["input_hash"]) is None))
                        or not isinstance(row["outputs"], list)):
                    raise ValueError()
                if row["status"] == "completed" and (row["input_hash"] is None or not row["outputs"]):
                    raise ValueError()
                if row["error"] is not None and (not isinstance(row["error"], str) or re.fullmatch(r"PIPELINE_[A-Z_]+", row["error"]) is None):
                    raise ValueError()
                for output in row["outputs"]:
                    if (not isinstance(output, dict) or set(output) != {"path", "sha256"}
                            or not isinstance(output["sha256"], str) or re.fullmatch(r"[a-f0-9]{64}", output["sha256"]) is None):
                        raise ValueError()
                    self.artifact_path(output["path"])
                if row["work"] is not None and not self.artifact_path(row["work"]).is_relative_to(self.output):
                    raise ValueError()
            if data["final_video"] is not None:
                self.artifact_path(data["final_video"])
            if data["error"] is not None:
                error = data["error"]
                if (not isinstance(error, dict) or set(error) != {"stage", "code"} or error["stage"] not in STAGES
                        or not isinstance(error["code"], str) or re.fullmatch(r"PIPELINE_[A-Z_]+", error["code"]) is None):
                    raise ValueError()
            if data["status"] == "completed" and (any(s["status"] != "completed" for s in data["steps"].values())
                    or not data["steps"]["render"]["outputs"]
                    or data["final_video"] != data["steps"]["render"]["outputs"][0]["path"]):
                raise ValueError()
            return data
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ValueError("PIPELINE_STATE_CORRUPT") from None

    def save(self, document):
        atomic_json(self.path, document)

    def receipt_path(self, name):
        return self.child(f"receipts/{name}.json")

    def receipt(self, name, input_hash):
        path = self.receipt_path(name)
        if not path.exists():
            return None
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
            if set(row) != {"stage", "input_hash", "outputs"} or row["stage"] != name or row["input_hash"] != input_hash or not row["outputs"]:
                raise Blocked("PIPELINE_RECEIPT_CHANGED")
            self.check_outputs(row["outputs"])
            return row["outputs"]
        except (KeyError, TypeError, ValueError):
            raise Blocked("PIPELINE_RECEIPT_CHANGED") from None
