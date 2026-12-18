"""Persistent synthetic backend. Downloads are JSON metadata, never images/video."""

import hashlib
import json
import os
from pathlib import Path
import tempfile

from app.flow.adapter import FlowAdapter, Submission, GenerationResult, SubmissionUnknown, DownloadFailed
from app.flow.models import TaskSpec
from app.flow.state_store import JSONLedger, jobs_path
from app.identity.store import identifier


class SimulatedCrash(BaseException):
    """Simulate abrupt interruption after backend acceptance, for recovery tests."""


class FakeFlowAdapter(FlowAdapter):
    SCENARIOS = {"normal", "delayed", "needs_login", "generation_failed", "download_failed", "unknown", "crash_after_submit"}

    def __init__(self, directory: Path, *, scenario: str = "normal"):
        if scenario not in self.SCENARIOS:
            raise ValueError("UNKNOWN_FAKE_SCENARIO")
        self.directory, self.scenario = jobs_path(directory), scenario
        self.backend = JSONLedger(self.directory / "fake_backend.json",
                                  {"schema_version": 1, "simulation": True, "operations": {}})

    def _operations(self, data):
        if data.get("simulation") is not True or not isinstance(data.get("operations"), dict):
            raise ValueError("FAKE_BACKEND_CORRUPT")
        return data["operations"]

    def check_login(self):
        return self.scenario != "needs_login"

    def check_project(self, project_id):
        identifier(project_id)
        return True

    def register_references(self, reference_hashes):
        if not reference_hashes:
            raise ValueError("FAKE_REFERENCES_REQUIRED")
        return tuple("fake_ref_" + digest[:12] for digest in reference_hashes)

    def _generate(self, task, operation_key):
        if task.contains_personal_media:
            raise ValueError("PERSONAL_MEDIA_DISABLED")
        def submit(data):
            operations = self._operations(data)
            if operation_key in operations:
                if operations[operation_key]["input_key"] != task.input_key:
                    raise ValueError("OPERATION_KEY_INPUT_MISMATCH")
                return False
            operations[operation_key] = {
                "input_key": task.input_key, "asset_id": "fake_asset_" + hashlib.sha256(operation_key.encode()).hexdigest()[:24],
                "outcome": "unknown" if self.scenario == "unknown" else "failed" if self.scenario == "generation_failed" else "completed",
                "polls_remaining": 1 if self.scenario == "delayed" else 0,
                "download_failures_remaining": 1 if self.scenario == "download_failed" else 0,
                "outputs": task.settings.outputs,
            }
            return True
        created = self.backend.update(submit)
        if created and self.scenario == "crash_after_submit":
            raise SimulatedCrash("SIMULATED_CRASH_AFTER_ACCEPTANCE")
        if self.scenario == "unknown":
            raise SubmissionUnknown("FAKE_SUBMISSION_ACK_LOST")
        return Submission(operation_key)

    def generate_image(self, task: TaskSpec, operation_key: str):
        if task.settings.kind != "image":
            raise ValueError("IMAGE_TASK_REQUIRED")
        return self._generate(task, operation_key)

    def generate_video(self, task: TaskSpec, operation_key: str):
        if task.settings.kind != "video":
            raise ValueError("VIDEO_TASK_REQUIRED")
        return self._generate(task, operation_key)

    def get_generation_status(self, operation_key):
        def poll(data):
            operation = self._operations(data).get(operation_key)
            if operation is None:
                return GenerationResult("unknown")
            if operation["polls_remaining"] > 0:
                operation["polls_remaining"] -= 1
                return GenerationResult("generating")
            return GenerationResult(operation["outcome"], operation["asset_id"] if operation["outcome"] == "completed" else None)
        return self.backend.update(poll)

    def download(self, asset_id, destination):
        def find(data):
            matches = [(key, row) for key, row in self._operations(data).items() if row["asset_id"] == asset_id]
            if len(matches) != 1 or matches[0][1]["outcome"] != "completed":
                return None
            key, row = matches[0]
            if row["download_failures_remaining"]:
                row["download_failures_remaining"] -= 1
                return None
            return {"kind": "fake_flow_metadata_only", "not_media": True, "asset_id": asset_id,
                    "operation_key": key, "outputs": row["outputs"]}
        artifact = self.backend.update(find)
        if artifact is None:
            raise DownloadFailed("FAKE_DOWNLOAD_FAILED")
        destination = jobs_path(destination)
        if destination.suffix != ".json":
            raise ValueError("FAKE_DOWNLOAD_REQUIRES_JSON")
        raw = (json.dumps(artifact, indent=2) + "\n").encode("utf-8")
        if destination.exists():
            if destination.read_bytes() != raw:
                raise ValueError("FAKE_ARTIFACT_CHANGED")
            return destination
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".fake-download-", dir=destination.parent) as directory:
            temporary = Path(directory) / "artifact.json"
            temporary.write_bytes(raw)
            os.link(temporary, destination)
        return destination

    def stats(self):
        operations = self._operations(self.backend.read())
        return {"generated": len(operations), "outputs": sum(row["outputs"] for row in operations.values())}
