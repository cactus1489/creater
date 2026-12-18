"""Browser-neutral contracts, with no DOM, URL, credentials or network code.

No live implementation is supplied. Offline ports must use synthetic receipts
and fixture bytes only. find_operation returns evidence of one exact match or
None; it does NOT promise that Flow accepts/searches local operation keys.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from app.flow.models import TaskSpec


@dataclass(frozen=True)
class RemoteOperation:
    operation_key: str
    input_key: str
    project_id: str
    remote_job_id: str
    status: str
    asset_id: str | None = None


@dataclass(frozen=True)
class RemoteAsset:
    asset_id: str
    remote_job_id: str
    media_type: str


class BrowserBlocked(RuntimeError):
    """Safe error codes only; transport exceptions must not be logged."""


class BrowserNeedsLogin(BrowserBlocked):
    pass


class BrowserPort(ABC):
    # Live ports are denied by BrowserFlowAdapter before calling any method.
    offline = False

    @abstractmethod
    def session_active(self) -> bool: ...

    @abstractmethod
    def is_logged_in(self) -> bool: ...

    @abstractmethod
    def project_exists(self, project_id: str) -> bool: ...

    @abstractmethod
    def submit(self, task: TaskSpec, operation_key: str) -> RemoteOperation:
        """One submission attempt. Never retry internally after ambiguity."""

    @abstractmethod
    def find_operation(self, project_id: str, operation_key: str,
                       input_key: str) -> RemoteOperation | None:
        """Reconcile existing evidence only; never create a new operation."""

    @abstractmethod
    def get_operation(self, remote_job_id: str) -> RemoteOperation: ...

    @abstractmethod
    def get_asset(self, asset_id: str) -> RemoteAsset: ...

    @abstractmethod
    def download(self, asset: RemoteAsset, destination: Path) -> None:
        """Write fixture bytes to the new staging path; do not publish or retry."""

    @abstractmethod
    def close(self) -> None: ...
