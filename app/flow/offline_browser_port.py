"""Synthetic DOM BrowserPort only. No service URLs, authentication or uploads.

The journal is an offline submission barrier, not a Flow job/billing ledger.
Missing/corrupt evidence never authorizes another click. Login is always False.
"""

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import tempfile
from types import MappingProxyType
from uuid import uuid4
import zlib

from app.flow.adapter import SubmissionUnknown
from app.flow.browser_port import BrowserPort, BrowserBlocked, RemoteOperation, RemoteAsset
from app.flow.browser_session import BrowserSession, _local_path
from app.flow.models import GenerationSettings, TaskSpec
from app.flow.state_store import file_lock, StoreBusy


PROJECT_ID = "offline_fixture"
FIXTURE_SETTINGS = GenerationSettings("offline-fixture-v1", "image", resolution="fixture-9x16")
FIXTURE_REFERENCE_HASH = hashlib.sha256(b"offline synthetic reference; no source file").hexdigest()
JOURNAL_VERSION = 2
JOURNAL_MARKER = b"offline-port-v2\n"
CSP = "default-src 'none'; script-src 'unsafe-inline'; connect-src 'none'; form-action 'none'; base-uri 'none'"


def _fixture_png():
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    # Fixed RGB test-pattern bytes, not a generated image/video or user asset.
    pixels = (b"\x00" + b"\x30\x70\xa0" * 9) * 16
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 9, 16, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))


FIXTURE_PNG = _fixture_png()
FIXTURE_SHA256 = hashlib.sha256(FIXTURE_PNG).hexdigest()
BLANK_JS = "() => !!document.body && !document.body.childNodes.length && !document.head.childNodes.length"
GUARD_JS = """data => document.URL === 'about:blank' &&
    document.querySelector('#offline-fixture')?.dataset.token === data.token &&
    document.querySelector('#offline-fixture')?.dataset.project === data.project_id &&
    document.querySelector('meta[http-equiv="Content-Security-Policy"]')?.content === data.csp &&
    window.__sunnyOfflinePort?.version === 'offline-port-v1'"""
CALL_JS = "({action, data}) => window.__sunnyOfflinePort[action](data)"
FIXTURE_HTML = ('<!doctype html><meta http-equiv="Content-Security-Policy" content="' + CSP + '">'
                '<title>Offline BrowserPort fixture</title>') + r"""
<main id="offline-fixture" data-token="" data-project="">
  <textarea id="offline-prompt"></textarea><textarea id="offline-negative"></textarea>
  <button type="button" id="offline-submit">Submit synthetic job</button>
  <div id="offline-jobs"></div>
</main>
<script>
(() => {
  const root = document.querySelector('#offline-fixture');
  const jobs = document.querySelector('#offline-jobs');
  let prepared = null;
  const rows = () => Array.from(jobs.children);
  const snapshot = node => ({
    operation_key: node.dataset.key, input_key: node.dataset.input,
    project_id: node.dataset.project, remote_job_id: node.dataset.job,
    prompt_hash: node.dataset.promptHash, status: node.dataset.status,
    asset_id: node.dataset.asset || null, result_sha256: node.dataset.sha || null
  });
  const api = {
    version: 'offline-port-v1',
    bind(data) {
      if (root.dataset.token) throw new Error('already bound');
      root.dataset.token = data.token; root.dataset.project = data.project_id;
      return true;
    },
    prepare(data) { prepared = Object.freeze({...data}); return true; },
    count() { return rows().length; },
    read(data) {
      const found = rows().filter(row => row.dataset.job === data.remote_job_id);
      return found.length === 0 ? null : found.length === 1 ? snapshot(found[0]) : {ambiguous: true};
    },
    advance(data) {
      const found = rows().filter(row => row.dataset.job === data.remote_job_id);
      if (found.length !== 1) throw new Error('unidentified job');
      const node = found[0];
      const allowed = {submitted: ['generating', 'failed'], generating: ['completed', 'failed']};
      if (!(allowed[node.dataset.status] || []).includes(data.status)) throw new Error('invalid state');
      node.dataset.status = data.status;
      if (data.status === 'completed') { node.dataset.asset = data.asset_id; node.dataset.sha = data.result_sha256; }
      return true;
    }
  };
  document.querySelector('#offline-submit').addEventListener('click', () => {
    const data = prepared; prepared = null;
    if (!data || document.querySelector('#offline-prompt').value !== data.prompt ||
        document.querySelector('#offline-negative').value !== data.negative_prompt)
      throw new Error('input mismatch');
    if (rows().some(row => row.dataset.key === data.operation_key || row.dataset.input === data.input_key))
      throw new Error('duplicate');
    const node = document.createElement('div');
    node.textContent = 'Synthetic offline operation';
    Object.assign(node.dataset, {key: data.operation_key, input: data.input_key, project: data.project_id,
      job: data.remote_job_id, promptHash: data.prompt_hash, status: 'submitted'});
    jobs.appendChild(node);
  });
  Object.defineProperty(window, '__sunnyOfflinePort', {value: Object.freeze(api), writable: false, configurable: false});
})();
</script>
"""


@dataclass(frozen=True)
class SyntheticPrompt:
    prompt: str
    negative_prompt: str = ""
    synthetic_only: bool = True

    def __post_init__(self):
        if (self.synthetic_only is not True or not isinstance(self.prompt, str) or not self.prompt.strip()
                or not isinstance(self.negative_prompt, str) or max(len(self.prompt), len(self.negative_prompt)) > 8000):
            raise ValueError("SYNTHETIC_PROMPT_REQUIRED")

    @property
    def sha256(self):
        return hashlib.sha256((self.prompt + "\n" + self.negative_prompt).encode("utf-8")).hexdigest()


def _key(value):
    if not isinstance(value, str) or re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", value) is None:
        raise BrowserBlocked("OFFLINE_OPERATION_KEY_INVALID")
    return value


def _asset_id(job_id):
    return "offline_asset_" + job_id.removeprefix("offline_job_")


class OfflineBrowserPort(BrowserPort):
    offline = True
    _states = {"intent", "unknown", "submitted", "generating", "completed", "failed"}
    _fields = {"operation_key", "input_key", "project_id", "remote_job_id", "prompt_hash", "state", "last_confirmed_state", "asset_id", "result_sha256"}

    def __init__(self, session: BrowserSession, prompts):
        if not isinstance(session, BrowserSession) or session.config.session_root is None:
            raise BrowserBlocked("OFFLINE_SANDBOX_SESSION_REQUIRED")
        supplied = tuple(prompts)
        if not supplied or any(not isinstance(item, SyntheticPrompt) for item in supplied):
            raise BrowserBlocked("SYNTHETIC_PROMPT_REQUIRED")
        self._prompts = MappingProxyType({item.sha256: item for item in supplied})
        if len(self._prompts) != len(supplied):
            raise BrowserBlocked("DUPLICATE_PROMPT_BINDING")
        self.session, self._root = session, session.config.session_root
        self._token, self._page = uuid4().hex, None
        self._initialized = self._closed = False

    @property
    def directory(self):
        self.session.config.profile_path  # Revalidate the existing local-storage policy.
        return _local_path(self._root / "offline_port")

    @property
    def journal_path(self):
        return _local_path(self.directory / "journal.json")

    @property
    def _marker(self):
        return _local_path(self.directory / ".initialized")

    def _validate(self, document):
        try:
            if (type(document["version"]) is not int or document["version"] != JOURNAL_VERSION
                    or document["offline"] is not True or document["project_id"] != PROJECT_ID
                    or not isinstance(document["operations"], dict)):
                raise ValueError()
            for key, row in document["operations"].items():
                _key(key)
                if (not isinstance(row, dict) or set(row) != self._fields or row["operation_key"] != key
                        or row["project_id"] != PROJECT_ID or row["state"] not in self._states
                        or re.fullmatch(r"offline_job_[0-9a-f]{32}", row["remote_job_id"]) is None
                        or any(re.fullmatch(r"[0-9a-f]{64}", row[name]) is None for name in ("input_key", "prompt_hash"))):
                    raise ValueError()
                previous = row["last_confirmed_state"]
                known = {"submitted", "generating", "completed", "failed"}
                if (previous is not None and previous not in known
                        or row["state"] in known and previous != row["state"]
                        or row["state"] == "intent" and previous is not None):
                    raise ValueError()
                expected = (_asset_id(row["remote_job_id"]), FIXTURE_SHA256)
                actual = (row["asset_id"], row["result_sha256"])
                if actual != (expected if previous == "completed" else (None, None)):
                    raise ValueError()
        except Exception:
            raise BrowserBlocked("OFFLINE_JOURNAL_INVALID") from None
        return document

    def _read(self):
        path, marker = self.journal_path, self._marker
        if path.exists() != marker.exists():
            raise BrowserBlocked("OFFLINE_JOURNAL_MISSING")
        if not path.exists():
            return {"version": JOURNAL_VERSION, "offline": True, "project_id": PROJECT_ID, "operations": {}}
        try:
            if path.stat().st_size > 8 * 1024 * 1024 or marker.read_bytes() != JOURNAL_MARKER:
                raise ValueError()
            return self._validate(json.loads(path.read_text(encoding="utf-8")))
        except Exception:
            raise BrowserBlocked("OFFLINE_JOURNAL_INVALID") from None

    def _save(self, document):
        temporary = None
        try:
            self._validate(document)
            raw = (json.dumps(document, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
            if len(raw) > 8 * 1024 * 1024:
                raise ValueError()
            with tempfile.NamedTemporaryFile(dir=self.directory, prefix=".journal-", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(raw); stream.flush(); os.fsync(stream.fileno())
            os.replace(temporary, self.journal_path)
            if not self._marker.exists():
                with self._marker.open("xb") as marker:
                    marker.write(JOURNAL_MARKER); marker.flush(); os.fsync(marker.fileno())
        except Exception:
            raise BrowserBlocked("OFFLINE_JOURNAL_WRITE_FAILED") from None
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    @contextmanager
    def _journal(self):
        try:
            with file_lock(_local_path(self.directory / "journal.lock"), root=self._root):
                yield self._read()
        except StoreBusy:
            raise BrowserBlocked("OFFLINE_PORT_BUSY") from None

    def _guard(self):
        return (self._page is not None and self._page is self.session._page and self._page.url == "about:blank"
                and self._page.evaluate(GUARD_JS, {"token": self._token, "project_id": PROJECT_ID, "csp": CSP}) is True)

    def _ready(self):
        if self.offline is not True or self._closed or not self._initialized or not self.session.session_active():
            raise BrowserBlocked("OFFLINE_SESSION_UNAVAILABLE")
        try:
            if not self._guard():
                raise ValueError()
        except Exception:
            raise BrowserBlocked("OFFLINE_FIXED_PAGE_REQUIRED") from None

    def _call(self, action, data):
        self._ready()
        return self._page.evaluate(CALL_JS, {"action": action, "data": data})

    def initialize(self):
        if self._initialized:
            self._ready(); return
        if self._closed or not self.session.session_active():
            raise BrowserBlocked("OFFLINE_SESSION_UNAVAILABLE")
        page = self.session._page
        if page is None or page.url != "about:blank" or page.evaluate(BLANK_JS) is not True:
            raise BrowserBlocked("OFFLINE_BLANK_PAGE_REQUIRED")
        with self._journal() as document:
            if not self.journal_path.exists(): self._save(document)
        try:
            self._page = page
            page.set_content(FIXTURE_HTML, timeout=5000)
            page.evaluate(CALL_JS, {"action": "bind", "data": {"token": self._token, "project_id": PROJECT_ID}})
            self._initialized = True
            self._ready()
        except Exception:
            raise BrowserBlocked("OFFLINE_INITIALIZE_FAILED") from None

    def session_active(self):
        try:
            self._ready(); return True
        except Exception:
            return False

    def is_logged_in(self):
        return False

    def project_exists(self, project_id):
        return project_id == PROJECT_ID and self.session_active()

    def _payload(self, task):
        if (not isinstance(task, TaskSpec) or task.contains_personal_media
                or task.project_id != PROJECT_ID or task.reference_hashes != (FIXTURE_REFERENCE_HASH,)
                or task.settings != FIXTURE_SETTINGS):
            raise BrowserBlocked("OFFLINE_SYNTHETIC_TASK_REQUIRED")
        payload = self._prompts.get(task.prompt_hash)
        if not isinstance(payload, SyntheticPrompt) or payload.sha256 != task.prompt_hash or payload.synthetic_only is not True:
            raise BrowserBlocked("PROMPT_HASH_MISMATCH")
        return payload

    def _unknown(self, document, row):
        row["state"] = "unknown"
        try: self._save(document)
        except BrowserBlocked: pass  # The already-durable intent still forbids another click.

    def _read_dom(self, row):
        return self._call("read", {"remote_job_id": row["remote_job_id"]})

    def _accept(self, document, row, observed):
        try:
            if not isinstance(observed, dict) or any(observed[name] != row[name] for name in
                    ("operation_key", "input_key", "project_id", "remote_job_id", "prompt_hash")):
                raise ValueError()
            status = observed["status"]
            if status not in {"submitted", "generating", "completed", "failed"}:
                raise ValueError()
            previous = row["last_confirmed_state"]
            if previous in {"completed", "failed"} and status != previous:
                raise ValueError()
            if previous == "generating" and status == "submitted":
                raise ValueError()
            expected = (_asset_id(row["remote_job_id"]), FIXTURE_SHA256) if status == "completed" else (None, None)
            if (observed["asset_id"], observed["result_sha256"]) != expected:
                raise ValueError()
            if row["asset_id"] is not None and (status != "completed" or row["asset_id"] != expected[0]):
                raise ValueError()
        except Exception:
            self._unknown(document, row)
            raise SubmissionUnknown("OFFLINE_RECEIPT_UNCONFIRMED") from None
        row.update(state=status, last_confirmed_state=status, asset_id=expected[0], result_sha256=expected[1])
        self._save(document)
        return RemoteOperation(row["operation_key"], row["input_key"], PROJECT_ID,
                               row["remote_job_id"], status, row["asset_id"])

    def _refresh(self, document, row):
        try: observed = self._read_dom(row)
        except Exception:
            self._unknown(document, row)
            raise SubmissionUnknown("OFFLINE_RECEIPT_UNCONFIRMED") from None
        if observed is None:
            self._unknown(document, row)
            return None
        return self._accept(document, row, observed)

    def submit(self, task, operation_key):
        self._ready()
        payload, key = self._payload(task), _key(operation_key)
        with self._journal() as document:
            rows = document["operations"]
            if key in rows:
                row = rows[key]
                if row["input_key"] != task.input_key:
                    raise BrowserBlocked("OPERATION_KEY_INPUT_MISMATCH")
                if row["state"] in {"intent", "unknown"}:
                    raise SubmissionUnknown("OFFLINE_RESUBMIT_FORBIDDEN")
                raise BrowserBlocked("DUPLICATE_OFFLINE_SUBMISSION")
            if any(row["input_key"] == task.input_key for row in rows.values()):
                raise BrowserBlocked("DUPLICATE_OFFLINE_INPUT")
            row = {"operation_key": key, "input_key": task.input_key, "project_id": PROJECT_ID,
                   "remote_job_id": "offline_job_" + uuid4().hex, "prompt_hash": task.prompt_hash,
                   "state": "intent", "last_confirmed_state": None, "asset_id": None, "result_sha256": None}
            rows[key] = row
            self._save(document)  # Durable BEFORE fill/prepare/click. No automatic retry.
            try:
                prompt, negative = self._page.locator("#offline-prompt"), self._page.locator("#offline-negative")
                prompt.fill(payload.prompt, timeout=5000)
                negative.fill(payload.negative_prompt, timeout=5000)
                if prompt.input_value() != payload.prompt or negative.input_value() != payload.negative_prompt:
                    raise ValueError()
                self._call("prepare", {**row, "prompt": payload.prompt, "negative_prompt": payload.negative_prompt})
                self._page.locator("#offline-submit").click(timeout=5000)
                return self._accept(document, row, self._read_dom(row))
            except Exception:
                self._unknown(document, row)
                raise SubmissionUnknown("OFFLINE_SUBMISSION_UNKNOWN") from None

    def find_operation(self, project_id, operation_key, input_key):
        self._ready(); key = _key(operation_key)
        with self._journal() as document:
            row = document["operations"].get(key)
            if row is None: return None
            if project_id != PROJECT_ID or row["input_key"] != input_key:
                raise BrowserBlocked("OFFLINE_LOOKUP_IDENTITY_MISMATCH")
            return self._refresh(document, row)

    def _find_job(self, document, remote_job_id):
        rows = [row for row in document["operations"].values() if row["remote_job_id"] == remote_job_id]
        if len(rows) != 1: raise BrowserBlocked("OFFLINE_JOB_NOT_FOUND")
        return rows[0]

    def get_operation(self, remote_job_id):
        self._ready()
        with self._journal() as document:
            result = self._refresh(document, self._find_job(document, remote_job_id))
            if result is None: raise SubmissionUnknown("OFFLINE_RECEIPT_UNCONFIRMED")
            return result

    def advance_operation(self, remote_job_id, status):
        """Explicit fixture transition; status queries never advance the job."""
        self._ready()
        with self._journal() as document:
            row = self._find_job(document, remote_job_id)
            current = self._refresh(document, row)
            if current is None: raise SubmissionUnknown("OFFLINE_RECEIPT_UNCONFIRMED")
            allowed = {"submitted": {"generating", "failed"}, "generating": {"completed", "failed"}}
            if status not in allowed.get(current.status, set()):
                raise BrowserBlocked("OFFLINE_TRANSITION_INVALID")
            data = {"remote_job_id": remote_job_id, "status": status}
            if status == "completed": data.update(asset_id=_asset_id(remote_job_id), result_sha256=FIXTURE_SHA256)
            try:
                self._call("advance", data)
                return self._accept(document, row, self._read_dom(row))
            except Exception:
                self._unknown(document, row)
                raise SubmissionUnknown("OFFLINE_TRANSITION_UNKNOWN") from None

    def get_asset(self, asset_id):
        self._ready()
        with self._journal() as document:
            rows = [row for row in document["operations"].values() if row["asset_id"] == asset_id and asset_id]
            if len(rows) != 1: raise BrowserBlocked("OFFLINE_ASSET_NOT_FOUND")
            operation = self._refresh(document, rows[0])
            if operation is None or operation.status != "completed":
                raise BrowserBlocked("OFFLINE_ASSET_NOT_COMPLETED")
            return RemoteAsset(asset_id, operation.remote_job_id, "image/png")

    def download(self, asset, destination):
        if not isinstance(asset, RemoteAsset) or asset != self.get_asset(asset.asset_id):
            raise BrowserBlocked("OFFLINE_ASSET_IDENTITY_MISMATCH")
        try:
            destination = _local_path(destination)
            if (not destination.is_relative_to(self.session.config.temporary_path)
                    or destination.suffix.lower() != ".png"):
                raise ValueError()
        except Exception:
            raise BrowserBlocked("OFFLINE_DOWNLOAD_PATH_INVALID") from None
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("xb") as stream: stream.write(FIXTURE_PNG)
            if hashlib.sha256(destination.read_bytes()).hexdigest() != FIXTURE_SHA256:
                raise ValueError()
        except Exception:
            raise BrowserBlocked("OFFLINE_DOWNLOAD_FAILED") from None

    def submission_count(self):
        return self._call("count", {})

    def close(self):
        if self._closed: return
        try: self.session.close()
        except Exception: raise BrowserBlocked("OFFLINE_CLOSE_FAILED") from None
        self._closed = True
