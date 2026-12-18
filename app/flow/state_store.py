"""JSON transactions and process-safe locks, confined to jobs/."""

from contextlib import contextmanager
import copy
from datetime import datetime
import errno
import json
import os
from pathlib import Path
import tempfile
import time

from app.flow.models import Job, JobState, TaskSpec, timestamp
from app.identity.store import identifier
from app.planner.reel_plan import JOBS_ROOT
from app.flow.online_execution_barrier import reject_legacy_write


class StoreBusy(RuntimeError):
    pass


def jobs_path(path: Path) -> Path:
    path = Path(path).resolve()
    if not path.is_relative_to(JOBS_ROOT.resolve()) or path == JOBS_ROOT.resolve():
        raise ValueError("FLOW_STORAGE_REQUIRES_JOBS_SUBDIRECTORY")
    return path


@contextmanager
def file_lock(path: Path, *, root: Path | None = None):
    if root is None:
        path = jobs_path(path)
    else:
        # An explicit boundary is used only by the local browser session.
        # Ledger callers retain the default jobs/ restriction.
        root, path = Path(root), Path(path)
        if (not root.is_absolute() or not path.is_absolute()
                or ".." in root.parts or ".." in path.parts
                or root.resolve() != root or path.resolve() != path
                or path == root or not path.is_relative_to(root)):
            raise ValueError("SESSION_LOCK_REQUIRES_LOCAL_SUBDIRECTORY")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Windows can lock [0, 1) on an empty file. Lock before initialization,
    # and avoid deferred writes that could cross the native lock boundary.
    stream = path.open("a+b", buffering=0)
    locked = False
    try:
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
        except OSError as error:
            if os.name == "nt":
                winerror = getattr(error, "winerror", None)
                # CRT _locking reports lock contention as EACCES without a
                # winerror. An explicit access/sharing denial is not equivalent.
                contention = (winerror == 33 or
                              (winerror is None and error.errno == errno.EACCES))
            else:
                contention = error.errno in (errno.EACCES, errno.EAGAIN)
            if contention:
                raise StoreBusy("FLOW_STORE_BUSY") from None
            raise
        stream.seek(0, 2)
        if stream.tell() == 0:
            if stream.write(b"0") != 1:
                raise OSError(errno.EIO, "LOCK_INITIALIZATION_SHORT_WRITE")
            stream.flush()
        yield
    finally:
        try:
            if locked:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        finally:
            stream.close()


def atomic_json(path: Path, document: dict):
    path = jobs_path(path)
    reject_legacy_write(path)
    raw = (json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".flow-", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        # The temp handle is closed. Windows readers may still briefly deny
        # replacement; retry the same serialized snapshot, not its callback.
        for attempt in range(4):
            try:
                os.replace(temporary, path)
                break
            except PermissionError as error:
                if getattr(error, "winerror", None) not in (5, 32, 33) or attempt == 3:
                    raise
                time.sleep(0.05 * (2 ** attempt))
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


class JSONLedger:
    def __init__(self, path: Path, initial: dict):
        self.path, self.initial = jobs_path(path), initial
        reject_legacy_write(self.path)

    def _read(self):
        if not self.path.exists():
            return copy.deepcopy(self.initial)
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("schema_version") != 1:
                raise ValueError()
            return data
        except (ValueError, OSError):
            raise ValueError("FLOW_LEDGER_CORRUPT") from None

    def read(self):
        with file_lock(self.path.with_suffix(".lock")):
            return self._read()

    def update(self, callback):
        with file_lock(self.path.with_suffix(".lock")):
            data = self._read()
            result = callback(data)
            atomic_json(self.path, data)
            return copy.deepcopy(result)


class StateStore:
    def __init__(self, directory: Path):
        self.directory = jobs_path(directory)
        self.path = self.directory / "flow_state.json"
        self.ledger = JSONLedger(self.path, {"schema_version": 1, "simulation": True, "jobs": {}})

    def _jobs(self, data):
        try:
            if data.get("simulation") is not True or not isinstance(data["jobs"], dict):
                raise ValueError()
            jobs = {key: Job.from_dict(value) for key, value in data["jobs"].items()}
            if any(key != job.task.job_id for key, job in jobs.items()):
                raise ValueError()
            return jobs
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ValueError("FLOW_LEDGER_CORRUPT") from None

    def update(self, callback):
        def mutation(data):
            jobs = self._jobs(data)
            result = callback(jobs)
            data["jobs"] = {key: Job.from_dict(job.to_dict()).to_dict() for key, job in jobs.items()}
            return result
        return self.ledger.update(mutation)

    def register(self, task: TaskSpec, *, now: datetime):
        def add(jobs):
            if task.job_id in jobs or any(job.task.input_key == task.input_key for job in jobs.values()):
                raise ValueError("DUPLICATE_JOB_ID_OR_INPUT")
            job = Job(task, created_at=timestamp(now), updated_at=timestamp(now))
            jobs[task.job_id] = job
            return job
        return self.update(add)

    def get(self, job_id: str):
        identifier(job_id)
        jobs = self._jobs(self.ledger.read())
        if job_id not in jobs:
            raise ValueError("FLOW_JOB_NOT_FOUND")
        return jobs[job_id]

    def read_snapshot(self, path: Path | None = None):
        """Read one existing atomic snapshot without locks, mkdir or writes.

        A writer may replace the ledger concurrently. The opened file describes
        one snapshot; status never creates a missing store or its lock file.
        """
        path = jobs_path(path if path is not None else self.path)
        if path.suffix.lower() != ".json":
            raise ValueError("INVALID_LEDGER_PATH")
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise ValueError("FLOW_LEDGER_NOT_FOUND") from None
        except UnicodeError:
            raise ValueError("FLOW_LEDGER_CORRUPT") from None
        except OSError:
            raise ValueError("FLOW_LEDGER_READ_FAILED") from None
        try:
            data = json.loads(raw)
            if not isinstance(data, dict) or type(data.get("schema_version")) is not int or data["schema_version"] != 1:
                raise ValueError()
        except ValueError:
            raise ValueError("FLOW_LEDGER_CORRUPT") from None
        return self._jobs(data)

    def list_failed(self):
        return [job for job in self._jobs(self.ledger.read()).values() if job.state == JobState.FAILED]

    def list_unfinished(self):
        return [job for job in self._jobs(self.ledger.read()).values() if job.state != JobState.REVIEWED]

    def transition(self, job_id: str, state: JobState, *, now: datetime):
        def change(jobs):
            jobs[job_id].move(state, now)
            return jobs[job_id]
        return self.update(change)

    def review(self, job_id: str, *, user_confirmed: bool, now: datetime):
        if user_confirmed is not True:
            raise ValueError("USER_REVIEW_CONFIRMATION_REQUIRED")
        return self.transition(job_id, JobState.REVIEWED, now=now)

    def job_lock(self, job_id: str):
        return file_lock(self.directory / "job_locks" / f"{identifier(job_id)}.lock")
