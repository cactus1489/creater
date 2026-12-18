# Local Runtime artifact registration

This path captures fixed synthetic HTML through OnlineBrowserPort, validates its
PNG, and registers the existing file without changing its bytes/path/mtime.
Actual Chromium capture does not turn a fixture into service-generated media:
`kind=synthetic_fixture`, `media_type=image/png`, `producer=local_playwright_runtime`,
`metadata.capture_backend=playwright_chromium`, `metadata.source=fixed_local_html`.
Real Flow image/video registration remains unsupported.

## Design and implementation scope

The existing OnlineRunRecord has no Artifact field and does not allow a direct
`prepared -> registered` transition. No online state transition is added or faked.
The registration companion lives in `OnlineRunStore.directory/runtime_artifacts/`
and binds to the complete prepared record (job, plan, approval id/revision), root
id and physical root. `registered` in this receipt means local fixture registration
only. The core OnlineRunStore stays `prepared`, revision 1.

The minimal approach adds one registration module, its tests and this document.
Port gets a memory-only record identity comparison. The existing Sandbox check
gets an opt-in automatic-registration branch. Runtime, ArtifactStore,
OnlineRunStore, Fake/Offline and `.wsb` are unchanged. Altering the OnlineRunRecord
schema or simulating submission/completion would conflate a local diagnostic with
actual service execution, so those approaches are excluded.

Implementation/verification sequence: tests first, standalone registration,
record identity hook, Sandbox CLI integration, targeted tests, full regressions,
existing-file SHA-256 comparison. Host tests inject drivers; no Chromium/network.

## API and transaction boundaries

```python
capture_and_register_runtime_fixture(
    run_store=runs, job_id=job_id, artifact_store=artifacts, root_id=root_id,
    port=active_local_port,  # omit on registration-only retry
)
```

This function never starts/closes a Port, changes a Job, submits, downloads,
installs, scans for files, or retries automatically. The caller owns Port cleanup.
Use explicit trusted local stores/roots. No JOBS_ROOT, project-root inference or
unapproved Sandbox root is used.

1. A dedicated per-job registration lock serializes the complete operation.
2. Under the existing short Job Lock, verify an exact prepared record and Port
   binding, then atomically persist `capture_pending` before requesting capture.
3. Release Job Lock before Port invocation: the Port performs its own Preflight,
   short Job Lock and Session Lock checks. Those policies are not bypassed.
4. Verify evidence title/text, dimensions, SHA-256, size, PNG signature, chunk CRC,
   bounded zlib stream, static 8-bit RGB/RGBA scanlines and MIME classification.
   Use ArtifactStore.resolve and reject links/hardlinks/path escapes.
5. Persist `registration_pending` with the full immutable Artifact before publish.
6. ArtifactStore adopts the existing PNG and publishes its immutable manifest.
   Reload/verify that manifest before claiming artifact registration.
7. Recheck the original prepared record under Job Lock; atomically commit and
   read back the companion receipt as `registered`.

The id hashes a versioned canonical tuple of the complete prepared record,
logical root id, normalized physical root and relative file path. Asset and
operation ids are deterministic local capture identifiers, not remote ids.
No retry-time timestamp/UUID is included. A newly captured PNG has a unique path;
retries use the already persisted path/id/metadata and never capture again.

The two stores are not one atomic transaction. Receipts use fsync + atomic
replacement and a checksum; hashes detect corruption, not malicious rewriting,
authentic approval, rollback by a privileged writer, or power-loss durability of
all NTFS directory entries.

## Failure and retry policy

| Condition | Behavior |
| --- | --- |
| No prior capture, no active bound Port | Refuse; do not create a capture intent. |
| Capture intent exists but evidence was not persisted | `RUNTIME_ARTIFACT_CAPTURE_UNKNOWN`; no automatic recapture. Manual review required, even if interruption may have occurred before capture. |
| Known capture, publication I/O failure | Keep the PNG and pending receipt; retry registration only. |
| Registration lock/ArtifactStore lock contention | Busy, retryable; no capture on retry. |
| Manifest/identity conflict | Conflict, not busy; do not automatically retry/overwrite. |
| SHA/PNG/path/link/receipt mismatch | Refuse; preserve files and records. |
| Artifact committed, companion write fails | `RUNTIME_ARTIFACT_LINK_PENDING`, `artifact_registered=true`, `run_linked=false`; retry only the pending registration/link operation. |
| Job state/identity changed | Refuse link; preserve the Artifact and core record. |
| Registered receipt exists | Revalidate PNG/manifest and return the same Artifact; never recapture. |

The capture-to-evidence commit gap is intentionally fail-closed: if a process dies
there, no directory scan or invented success is used to recover an unknown PNG.
An existing independent Runtime/Port diagnostic still retains its original
behavior; one-capture guarantees apply to this registration entry point.

## Sandbox execution

Keep the existing offline `.wsb`, read-only shares, dedicated profile and existing
Runtime environment variables. No network setting change is needed. Inside the
network-disabled Sandbox, with other test Chromium closed:

```powershell
& 'C:\Python312\python.exe' -B -s -P -m app.flow.playwright_runtime_check --local-runtime-test --approve-browser-launch --register-artifact
$LASTEXITCODE
```

The check prints `registration_context` BEFORE capture, so a failed run can still
be located without scanning user files. Success includes `ARTIFACT_OK`,
`CLEANUP_OK`, an Artifact id and `run_linked=true`. Guest-local temp contains PNG
and `.artifacts/manifests`; the guest-local run directory contains the companion
receipt and the unchanged `online_runs.json`.

Use the printed context values verbatim for a registration-only retry, including
after a process interruption with a persisted `registration_pending` receipt:

```powershell
& 'C:\Python312\python.exe' -B -s -P -m app.flow.runtime_artifact_registration --run-directory '<run_directory>' --job-id '<job_id>' --artifact-root '<artifact_root>' --root-id local_runtime
$LASTEXITCODE
```

This retry command does not construct a Port, import/start a Playwright driver,
capture, or request a new approval. Re-running the capture CHECK command creates
a new diagnostic Job; it is not the same-Job registration retry command.

Sandbox follow-up: verify actual Chromium PNG decoding/metadata, preserved PNG
bytes/mtime, registered manifest + companion linkage, same-id retry and unchanged
prepared core record. With a test-only process, interrupt before manifest publish,
after manifest publish and before companion commit, then retry the SAME context.
Never delete locks/manifests, modify approval records or weaken path validation
to force recovery. A leftover temporary hardlink is refused for manual review.

Host tests also terminate registration-only Python child processes with
`os._exit(73)` before/after manifest publication; these are actual process exits,
not real Chromium execution or actual Sandbox evidence.

## Verify the SAME registered Sandbox job

The previous success JSON's `registration` object is the source of ALL five
values below. Do not run the capture-check command again to obtain them: that
creates a different Job. Keep the same Sandbox alive; its local data disappears
when that Sandbox is closed.

`config/check_runtime_artifact_idempotency.py` is a TEST-ONLY file diagnostic.
It retries the original registered job twice with `port=None`, and compares PNG
bytes/SHA-256/mtime, manifest bytes/mtime/file set, receipt bytes/mtime and original
run ledger bytes/mtime. It counts all manifest JSON files in the approved root,
and separately requires exactly one matching Artifact ID. Total count may be
greater than 1 because the root can contain other jobs.

An already `registered` receipt is not rewritten by normal registration, so a
write-failure injection there would not exercise recovery. `--check-recovery`
creates a NEW minimal ledger/receipt fixture beside the original run directory,
with the SAME job id, prepared record, original PNG and original ArtifactStore.
Only this copied receipt is set to `registration_pending`. Its commit is injected
to fail, then retried without injection. The original receipt is never downgraded.
The returned `recovery.isolated_copy=true` identifies this separate test. No PNG,
manifest or source/approval/project directory is copied or recreated.

In the SAME Sandbox (no Chromium/browser approval needed):

```powershell
$env:PYTHONPATH = 'C:\SunnyAIReels;C:\PythonPackages'
$env:PYTHONHOME = $null
$env:PYTHONDONTWRITEBYTECODE = '1'
$runDirectory = '<registration.run_directory>'
$jobId = '<registration.job_id>'
$artifactRoot = '<registration.artifact_root>'
$rootId = '<registration.root_id>'
$artifactId = '<registration.artifact_id>'
& 'C:\Python312\python.exe' -B -s -P 'C:\SunnyAIReels\config\check_runtime_artifact_idempotency.py' --verify-existing-job --check-recovery --run-directory $runDirectory --job-id $jobId --artifact-root $artifactRoot --root-id $rootId --expected-artifact-id $artifactId
$LASTEXITCODE
```

Expected output EXCERPT (placeholders below are not measured Sandbox results):

```json
{
  "ok": true,
  "code": "RUNTIME_ARTIFACT_IDEMPOTENCY_OK",
  "before": {
    "artifact_id": "<original ID>",
    "matching_artifact_count": 1,
    "sha256": "<original PNG SHA-256>",
    "receipt_state": "registered",
    "record_state": "prepared",
    "record_revision": 1
  },
  "after": {
    "artifact_id": "<same original ID>",
    "matching_artifact_count": 1,
    "sha256": "<same original PNG SHA-256>",
    "receipt_state": "registered",
    "record_state": "prepared",
    "record_revision": 1
  },
  "recovery": {
    "isolated_copy": true,
    "failure": {
      "code": "RUNTIME_ARTIFACT_LINK_PENDING",
      "artifact_registered": true,
      "run_linked": false,
      "receipt_state": "registration_pending"
    },
    "after": {
      "artifact_id": "<same original ID>",
      "receipt_state": "registered",
      "record_state": "prepared"
    }
  },
  "browser_started": false,
  "capture_executed": false,
  "external_service_actions": false
}
```

Actual output also includes numeric `artifact_count` before/after; both must be
the same N (not necessarily 1). All `unchanged` fields must be true and exit code
must be 0. The check fails closed
on mismatched id, corrupted content, missing job/receipt, duplicate ID or store
contention. Do not delete originals or edit real receipts to force a pass.
Perform this check while other registration writers are idle; concurrent root or
ledger changes cannot be attributed to this test and make comparison unreliable.
