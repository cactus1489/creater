"""Future browser boundary. Only the local fake implementation exists."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from app.flow.models import TaskSpec


@dataclass(frozen=True)
class Submission:
    operation_key: str


@dataclass(frozen=True)
class GenerationResult:
    status: str
    asset_id: str | None = None


class SubmissionUnknown(RuntimeError):
    pass


class DownloadFailed(RuntimeError):
    pass


class FlowAdapter(ABC):
    @abstractmethod
    def check_login(self) -> bool: ...

    @abstractmethod
    def check_project(self, project_id: str) -> bool: ...

    @abstractmethod
    def register_references(self, reference_hashes: tuple[str, ...]) -> tuple[str, ...]:
        """Prepare approved references. This stage's fake takes hashes only."""

    @abstractmethod
    def generate_image(self, task: TaskSpec, operation_key: str) -> Submission: ...

    @abstractmethod
    def generate_video(self, task: TaskSpec, operation_key: str) -> Submission: ...

    @abstractmethod
    def get_generation_status(self, operation_key: str) -> GenerationResult: ...

    @abstractmethod
    def download(self, asset_id: str, destination: Path) -> Path: ...
