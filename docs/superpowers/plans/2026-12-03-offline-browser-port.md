# Offline BrowserPort implementation

Scope approved by the user's BrowserPort implementation request. Work in the
existing project only; no browser, credentials, personal media or network.

## Design and decisions

Add a transport-neutral BrowserPort ABC and a FlowAdapter-compatible
BrowserFlowAdapter. The latter accepts offline ports only. A FakeBrowserPort
lives in tests, not in the existing FakeFlowAdapter. Keep all existing engine,
policy, simulation ledger and CLI files unchanged. The engine must continue to
reject this new adapter; this phase tests its boundary directly.

Use the existing JSONLedger and OS locks in a separate, explicitly offline
browser receipt store. Persist submission intent before invoking the port. An
existing operation may only be reconciled, never submitted again, including
after restart, timeout, disconnect or interrupted receipt persistence. Match
project, operation key and input fingerprint before trusting remote evidence.
The abstract lookup contract does not assume Flow exposes these identifiers.

For this phase download validation accepts PNG only, with explicit
expected dimensions and byte limits. Reuse installed FFprobe/FFmpeg for probing
and full decoding with file/pipe protocols only. Store SHA256 and byte count,
publish via a non-overwriting hard link, and recover an already published file
only against its durable receipt. No real browser implementation or media
generation is included.

## Implementation sequence

1. Write tests with a fixed non-personal PNG byte fixture and a FakeBrowserPort.
   Cover login/project/session checks, unknown submission/restart, duplicates,
   polling timeout, remote evidence mismatch, download failure and validation,
   existing-file protection, write-failure recovery, close and live-port denial.
2. Run the new tests red; implement the ABC and adapter to satisfy the contract.
3. Run new tests and existing Flow engine/status tests. Run the whole suite with
   the installed FFmpeg and network guards. Compare existing code/JSON/MP4 hashes.

## Review focus

- Concurrent or restarted submission: durable intent plus an operation lock.
- Missing/wrong remote evidence: manual review, never a replacement submission.
- Unknown byte payload: PNG signature, bounded size, dimensions, full decode.
- Download/state-save interruption: expected artifact persisted before publication.
- Live or personal inputs: rejected before any port method runs.

No git staging, commit, package installation or unrelated refactoring.

## Execution notes

- Added 25 browser-boundary tests. New tests were first run against the missing
  modules, then implemented. The Flow-related suite passed all 74 tests.
- Independent read-only review identified premature download of a preview or
  ambiguous asset. Two regression tests reproduced it before the fix. Only a
  completed receipt with no manual-review flag may now be downloaded; pending
  and failed operations cannot retain an accepted downloadable asset ID.
- Initial full-suite harness failed 54 fixture setups because it blocked newly
  created synthetic assets too, and one CLI test hit a child-output encoding
  mismatch. Existing production code/tests were not changed for either issue.
  The corrected harness allows only assets temp directories created during that
  process (registered by tempfile audit events), still denies existing private
  assets, and sets PYTHONIOENCODING=utf-8 plus PYTHONUTF8=1.
- Live BrowserPort implementations remain blocked. The offline flag is a trusted
  implementation declaration, not a network sandbox. Tests independently deny
  network calls, and the production engine still accepts only FakeFlowAdapter.

## Final verification (2026-12-03)

- Existing Python 3.12.13 and FFmpeg/FFprobe 9.1, no installations.
- Flow-related suite: 74 passed (25 new + 49 existing), 10.652 seconds.
- Full unittest discovery: 240 passed (215 existing + 25 new), 439.331 seconds,
  no skips. Network attempts: 0. Existing private asset access attempts: 0.
- Existing app/tests Python and jobs/output JSON/MP4: 141 files unchanged.
  The sorted path/SHA256 snapshot digest before and after was
  `6C022F471513F7D49A0AE4E352CC88410A11F764096B739E5355ADE379F28347`.
  New Python files were excluded from the after comparison. Personal asset
  originals were not opened or hashed. Temporary jobs/output roots: 0 remaining.
- Existing Fake adapter, engine, policy, simulation ledger, CLI, renderer and
  tests unchanged. Only the three requested Python files and this plan were added.
- No browser connection, Google request, upload, real generation or credit use.

Reproduce with the installed FFmpeg path in SUNNY_TEST_FFMPEG, PYTHONUTF8=1 and
PYTHONIOENCODING=utf-8:

```powershell
& '.venv/Scripts/python.exe' -B -m unittest discover -s tests -p 'test_flow*.py' -v
& '.venv/Scripts/python.exe' -B -m unittest discover -s tests -v
```

Future work requires separate authorization: live browser implementation and
observed UI behavior, actual prompt/reference transfer, upload/generation
consent and measured real quotas/costs. PNG-only offline download verification
does not claim support for every format offered by Flow.
