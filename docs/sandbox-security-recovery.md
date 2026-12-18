# Local Sandbox security and recovery verification

No operating modules, .wsb, security policies or existing data are modified.
New files: config/check_sandbox_security_recovery.py, its Host tests and this report.
The diagnostic NEVER calls the existing TCP _probe/run_check functions. It reuses
only the existing WSB reader and local adapter/default-route security snapshots.
No Chromium is necessary; previous real offline Runtime results remain prior
user-reported evidence, not a fresh execution claim.

## Security snapshot failure evidence

Before and after collection each retain the original single PowerShell process
and 15-second exit-wait limit. The fixed worker records startup, NetAdapter import,
adapter query, NetTCPIP import, route query and JSON serialization/output separately.
The adapter/route selection, WSB checks and security eligibility criteria remain
unchanged. Imports now name the system module manifests explicitly so import and
query latency can be distinguished; no modules are installed or downloaded.

`security_before` remains null if its collection throws. The independent
`security_after` attempt in finally still runs. A later success never substitutes
for a failed first snapshot: `security_unchanged=false`, exit code 1, no ACL/path/
recovery probes dispatched after preflight failure.

New fields in evidence.json:

- `security_before_error`, `security_after_error`: safe type/code, numeric OS
  information and timeout seconds where applicable; null on successful collection.
- `security_before_diagnostics`, `security_after_diagnostics`: PID, parent timing,
  six stage begin/end UTC events and elapsed times, partial stdout/stderr, last
  observed/completed stage, exit/termination evidence and truncation flags.

Snapshots contain security state only. Timing, PID and error fields never enter
the before/after equality comparison. Failed phases without an end event keep
null completed time/elapsed duration. A timeout after output still fails, and an
unconfirmed process termination is never reported as successful cleanup.

Streams are captured in temporary files, removed on close, with up to 65,536 bytes
per stream copied into evidence. Only the owned PowerShell process is killed on
timeout; a separate bounded three-second cleanup wait does not extend the 15-second
execution budget. WMI/CIM services and other processes are not terminated.
Raw local PowerShell errors may include module paths; preserve evidence locally.
See [snapshot timing details](sandbox-network-block.md#single-process-security-snapshot-timing).

This instrumentation does not fix slow Sandbox startup or prove network blocking.
The changed worker has not yet been run inside Sandbox by the assistant. Run the
existing opt-in recovery command only after separate approval for actual Sandbox
diagnostics; the network-probe command is not needed for this no-network check.

### Host validation after timing instrumentation

- New regression tests: 16 passed (six timeout stages are also separate subcases).
- Related suites: network snapshot/probe policy 37 passed; recovery policy 15 passed.
- Full regression: 1,024 tests, 1,004 passed, 20 skipped, zero failures/errors,
  exit 0, 2,351.539 seconds.
- Command: `.\.venv\Scripts\python.exe -B -m unittest discover -s tests`
  with `PYTHONDONTWRITEBYTECODE=1` inherited by child processes.
- Host coverage includes PowerShell syntax parsing without executing queries and
  killing/reaping an owned sleeping Python process. It does not establish actual
  Sandbox worker timing, CIM/module availability or network blocking.

## Reference settings (Host read-only)

config/chromium-offline-project.wsb SHA-256:
6449fb7876289e871f90402eba20a36e50c24501a7ed49b09627517bdbb15277

Networking Disable; five ReadOnly=true mappings; memory 4096MB; audio/video input,
printer and vGPU Disable; ClipboardRedirection Enable. No LogonCommand. These are
reference-file facts, not attestation of which .wsb launched an existing VM.
Clipboard remains an enabled host/guest data channel; this task does not change it.

The running WindowsSandbox/WindowsSandboxClient processes were observed on Host,
but their configuration command line was unavailable. No standalone wsb.exe CLI
was found. Windows terminal input through UI automation is prohibited by the
computer-use guidance, so the assistant does not inject commands into the VM.
The user must run the concrete command below and return its JSON/exit code.

## Scope and reuse

Existing Host tests already cover Store integrity/schema/CAS/UNIQUE, file links,
barrier multi-process exclusion, Coordinator crash boundaries, Controller crash
after consumption and lost acknowledgement recovery. They are retained unchanged.
This script adds observable Sandbox OS probes not covered by those Host results.

All explicit diagnostic data is exclusively a new directory under:
%LOCALAPPDATA%\SunnyAIReels\security_checks\<new UUID>.
There is no caller-supplied operating DB/artifact path. Fixtures use TEST_CREDIT,
browser-only synthetic approvals and fixed JSON bytes, with no user media.
Child CLI work paths must stay inside that diagnostic tree. No administrator
elevation, account creation, credential collection or security-setting changes.
ACL compiler scratch files use a subdirectory there; Windows itself may maintain
normal OS/module caches or logs, which are not claimed to be prevented.

## Actual probes and limits

- ACL: apply a protected DACL to a fresh test subdirectory for the current SID;
  observe current read/write, owner/ACE list and inherited child access. Impersonate
  the actual anonymous SID S-1-5-7 only within a short thread scope and attempt
  native file read/write. Revert in finally. Error 5 is required for each denial.
  An unavailable token is NOT a pass. This is not another authenticated local user;
  such an account test remains unverified without an authorized token/credentials.
  Ancestor ACLs also affect the actual file-open result. ACL-failure control uses
  a missing target; PermissionError fail-closed is additionally injected on Host.
- Paths: real symlink/junction/hardlink creation inside synthetic roots; unavailable
  privilege is not_performed, never elevated. Existing ArtifactStore validates
  aliases and portable traversal/ADS inputs. A controlled thread swaps a checked
  directory for a junction; the actual opened final path is observed via a handle.
  If an outside synthetic file was read before post-validation rejects the call,
  that is exposure_observed, NOT successful prevention. No operating fix is made.
- Recovery: each child uses a backup of a fresh, closed synthetic seed DB. Parent
  kills ONLY its own Popen handle at before_store, during_write, after_commit or
  before_response checkpoints. Reopen and verify integrity, consumed count and
  Controller recovery with consume patched to reject accidental resubmission.
  Unconsumed partials must go to review; consumed commits only reconcile links.
  These are TerminateProcess tests, not power-loss durability certification.
  before_store means before ExecutionStore.register (earlier local accounting
  intents may already exist); during_write means uncommitted SQL, not guaranteed
  physical partial-sector writes. after_commit is after the committed consume API;
  before_response is after Controller linking but before returning its result.
- Internal integration: SimulatedBrowserRuntime only (no browser), then Controller
  internal consumption. A Port cannot start from the resulting revision-2 Run;
  repeated Controller execution must reuse the one consumed attempt. Source hashes
  identify the actual shared modules used in the Sandbox diagnostic.
- Raw/obsolete writers: separate children deliberately bypass the barrier on
  isolated copies. One changes valid SQLite metadata; one overwrites current
  Coordinator JSON with an older valid snapshot while the common barrier is held.
  Successful bypass is an exposure even if Controller later denies inconsistent
  state. This emulates an obsolete writer; no actual old application binary is run.

Do not delete or restore journals manually. Evidence directories are retained for
inspection; links point only to other synthetic paths in the same new tree.
Parent and child processes never target the existing Pipeline/jobs/artifacts.

## Sandbox command (no network or browser)

Run INSIDE the existing offline Sandbox, in PowerShell:

```powershell
$env:PYTHONPATH = 'C:\SunnyAIReels'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONNOUSERSITE = '1'
$env:PYTHONHOME = $null
& 'C:\Python312\python.exe' -B -s -P 'C:\SunnyAIReels\config\check_sandbox_security_recovery.py' --security-recovery-test --approve-local-diagnostics
$LASTEXITCODE
```

Use the existing .wsb unchanged. The script is visible through its existing config
read-only mapping; tests do not need to be shared. It checks local adapters/routes
before and after but sends NO packets. Existing 15-second snapshot timeout remains;
failure stops security preflight rather than substituting empty/success data.

Evidence: a new work_directory/evidence.json plus final JSON on stdout. Preserve
the final JSON and exit code; do not send unrelated desktop/profile/user files.

| Exit | Meaning |
| --- | --- |
| 0 | All performed checks passed, unchanged security snapshots |
| 1 | Check/setup/integrity failure or security snapshot changed/failed |
| 2 | Security exposure observed; review required (raw writers are expected to expose the cooperative-lock limit) |
| 3 | Incomplete/inconclusive/unavailable checks, not a pass |

Any failed case remains failed even when other probes passed. A review_required
report does NOT certify the environment as secure. Report flags remain
executed=false, submission_allowed=false, browser_executed=false,
network_probe_executed=false, proves_all_external_network_blocked=false.

## Host verification

```powershell
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -p test_sandbox_security_recovery.py -v
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -q
```

Host tests create only isolated temporary data. PowerShell syntax/C# compilation
is checked WITHOUT executing ACL actions; actual ACL, anonymous impersonation,
junction/TOCTOU and diagnostic TerminateProcess observations require Sandbox.
No Host or prior user-reported result is promoted to fresh Sandbox evidence.

Results, source hashes and the final verification matrix follow after execution.

## Host focused evidence

- Read-only reference command: exit 0; Networking Disable, ReadOnly=true on all
  five mappings, memory 4096MB, existing ClipboardRedirection Enable; WSB SHA-256
  matches the value above. It is not a before-VM-launch measurement.
- New Host tests: 12 passed, zero failures/skips/errors, exit 0 (169.576 seconds).
  Earlier missing-script red test failed as intended before implementation.
  An additional compiler test initially hit WinError 206 because of double
  encoding; its test-only argument transport was corrected. Final ACL syntax/C#
  compilation check passed, exit 0, without executing any ACL action.
- Latest small ACL compiler-temp/exception-reporting changes are covered again
  by the complete discovery below; no operating module was changed.
- SHA-256 task-start comparison: all 159 existing app/test/config/doc files,
  including both .wsb and operating modules, unchanged. Only these three additions:

| New file | SHA-256 before full regression |
| --- | --- |
| config/check_sandbox_security_recovery.py | a8b8b43d9a7bc436401f4a02956caebc738d612aa589e359364a4de277f49950 |
| tests/test_sandbox_security_recovery.py | 23944876be4a4f4624798dccbc7af22ea383d4603a014807fa987770011238b4 |

Actual Sandbox observations remain pending until the user's final diagnostic JSON
and exit code are supplied. No Host mock result is counted in that column.


## Durable regression started

```json
{"command": ["D:\\dev\\AI\\Sunny-AI-Reels\\.venv\\Scripts\\python.exe", "-B", "-m", "unittest", "discover", "-s", "tests", "-q"], "source_files": 161, "started": "2026-12-14T01:02:09.558450+00:00"}
```


## Durable full regression result

```json
{"elapsed_seconds": 2850.078, "errors": 0, "exit_code": 0, "failed_tests": [], "failures": 0, "finished": "2026-12-14T01:49:39.625796+00:00", "passed": 988, "skipped": 20, "source_additions_during_run": [], "source_changes_during_run": [], "summary": "OK (skipped=20)", "total": 1008}
```

## Final Host result / pending Sandbox observation

The full Host suite completed with exit 0: 1008 total, 988 passed, 20 skipped,
zero failures/errors, 2850.078 seconds. Skipped tests are not counted as passes.
The preserved result survived server recovery. All 161 non-report source files
stayed unchanged during that run. At the pre-regression task-start comparison,
all 159 existing files were unchanged; only the three new files listed above
were added. Final WSB/diagnostic/test hashes match their recorded values.

| Verification area | Result | Evidence | Not verified |
| --- | --- | --- | --- |
| Sandbox settings | Host reference verified; actual VM pending | XML, five existing RO mappings, 4096MB, disabled network/input/printer/vGPU; unchanged WSB SHA | Which reference launched the existing VM; live before/after snapshots |
| ACL | Host syntax/compiler and failure-policy tests pass; VM pending | No actual Host ACL changes; anonymous/current-principal diagnostic ready | Actual DACL application, inherited effective access, another authenticated account |
| File replacement | VM pending | Isolated native junction/handle observation prepared | Actual replacement outcome/TOCTOU outside-read evidence |
| Path manipulation | Existing Host regression passed; VM pending | Store guards and rejection policy tests; no privilege bypass | Actual VM symlink/junction privileges and native race |
| Forced process termination | Existing Host regression passed; new VM diagnostic pending | Controller/Coordinator process-crash tests retained | Four diagnostic TerminateProcess checkpoints in Sandbox; power loss excluded |
| DB recovery | Host regression passed; VM pending | CAS, rollback, duplicate prevention; new diagnostic fixture/recovery tests | Actual copied-DB hot-journal recovery in VM |
| Old Writer | Actual old binary not tested | Fixed legacy JSON writer emulation prepared | Real obsolete binary compatibility and VM observations |
| Raw file Writer | VM pending | Direct writer diagnostic confined to synthetic copies | Actual bypass/accepted metadata/stale JSON observation in VM |
| Full regression | Host passed | 988 passed, 20 skipped, 0 failed/error; exit 0 | This is not a Sandbox full-suite execution |

Actual Sandbox items performed by the assistant: NONE. No new VM was launched,
no terminal/UI commands were injected, no real ACL was altered on Host, and no
network probe/browser/service/payment/user-media action ran. Existing user-reported
Chromium and limited TCP-denial results remain prior evidence only.

The user's Sandbox command/final JSON is still required. This is an environment
execution-channel limitation, not a security pass or a failed test disguised as
success. The computer-use SKILL.md requires guidance.md, which states:
"Do not run Windows terminal commands via UI automation directly or indirectly."
No standalone Sandbox exec CLI was found. Therefore manual execution is necessary.

No operating-code fixes are included. If the actual diagnostic observes an
exposure, changing ArtifactStore handle/path validation, ACL ownership, rollback
protection or writer isolation requires a separate scoped proposal/approval.
Remaining risks include enabled clipboard sharing, same-account raw/obsolete
writers, privileged file/DB replacement/rollback and untested power-loss behavior.
