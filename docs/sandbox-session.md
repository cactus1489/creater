# Windows Sandbox offline project session

This launcher reads project modules from the host through read-only mappings.
It does not copy the project into the Sandbox, install dependencies, download a
browser, contact Flow, authenticate, upload files, or start Sandbox itself.

## Configuration and mappings

Use `config/chromium-offline-project.wsb` for the project session.
`config/chromium-offline.wsb` remains the original, unchanged configuration.
The new file preserves all original options, including Networking=Disable,
ClipboardRedirection=Enable and all existing read-only runtime mappings.
There is no LogonCommand or automatic browser start.

| Sandbox path | Host contents | Access |
| --- | --- | --- |
| C:\SunnyAIReels\app | Project app directory | Read-only |
| C:\SunnyAIReels\config | Project config directory | Read-only |
| C:\Python312 | Existing Python 3.12.13 installation | Read-only |
| C:\PythonPackages | Existing .venv/Lib/site-packages | Read-only |
| C:\Chromium | Existing Chromium revision 1255 directory | Read-only |

The project root itself, .env, assets, output, jobs/browser_profiles and user
Chrome profiles are not shared. C:\SunnyAIReels contains only the two selected
code/config subdirectories. Source code is live: host edits become visible in
the guest. Recheck app/config for secrets before sharing newly added files.

The pre-share inspection checks text credential assignments, common provider-key
formats, JWTs, private-key markers, Python literal assignments, bytecode string
constants and filesystem redirects without printing candidate values. This is
a heuristic check, not a guarantee that all possible secrets can be detected.
Nineteen pre-existing .pyc files were inspected without executing them; four
differ from current source. They are preserved. The launcher points Python's
cache lookup at local temp/pycache and disables writes, so shared __pycache__
files are not used by launcher child processes.

## Run inside the Sandbox

Start the new .wsb manually when ready. Existing Sandbox instances do not
acquire new mappings by editing a host .wsb. The commands below are for a
Sandbox using the new configuration, not a host terminal.

Default: validate runtime paths, Python >=3.12, actual Playwright/greenlet import
origins, project module origin and Chromium executable, then print prepare JSON:

```powershell
powershell.exe -NoProfile -File C:\SunnyAIReels\config\run-sandbox-session.ps1
```

Expected fields include `mode=prepare_only`, `profile_root=sandbox_local`,
`playwright_installed=true`, `browser_started=false`, and the explicit Chromium
executable. Prepare does not create profile/lock/temp directories or start the
Playwright driver. No execution-policy settings are changed by the launcher.

Only when explicitly choosing to open an offline blank browser, use BOTH switches:

```powershell
powershell.exe -NoProfile -File C:\SunnyAIReels\config\run-sandbox-session.ps1 -OpenBlank -ApproveBrowserLaunch -ProfileName sunny_blank_001
```

Press Enter in the session terminal to close the owned runtime and release the
profile lock. Reusing an existing profile is rejected. Use a fresh profile name
for another browser run; profiles are not automatically deleted.

## Explicit DOM/PNG/network smoke test

This mode reuses the existing BrowserSession implementation. Its scope is only
app/flow/sandbox_smoke.py, config/run-sandbox-session.ps1,
tests/test_sandbox_smoke.py and this document. JOBS_ROOT, BrowserSession, ledger
storage, existing tests and both .wsb files are unchanged.

First close any existing browser session normally (Enter in the open-blank
terminal). Existing Chrome/Chromium, Edge, Firefox and headless browser process
names cause the smoke test to refuse execution. It does not attach to or kill
those processes. The launcher checks before Python execution; the smoke module
checks again before starting its session. Process-enumeration errors fail closed.

Run this command INSIDE the Sandbox:

```powershell
powershell.exe -NoProfile -File C:\SunnyAIReels\config\run-sandbox-session.ps1 -SmokeTest -ApproveBrowserLaunch
```

Both switches are required. Do not combine SmokeTest with OpenBlank or ProfileName.
The module chooses a new smoke_<UUID> profile and screenshot name for every run.
It never reuses sunny_blank_001 or another existing profile. A rare profile-name
collision is refused rather than overwriting/reusing it. Default prepare and
existing open-blank commands retain their original behavior.

The automated check opens one owned browser session, accesses its about:blank
page, injects fixed resource-free HTML, reads its title and DOM, then creates a
PNG under the Sandbox-local SessionRoot/temp directory using exclusive creation.
It validates the PNG signature, IHDR dimensions, terminal IEND marker and file
read-back. It does not export cookies, account state or real user pages.

The request check uses only https://offline-check.invalid/ping. It does not
replace the original route-abort handler or disable offline mode. Success
requires fetch rejection and a matching requestfailed event with net::ERR_FAILED.
A response, timeout or DNS error is a failure. This reproduces the browser abort
contract; it is not an independent proof of Windows network isolation. No real
service, Flow page, authentication or upload is part of the check.

Expected successful output (published only AFTER session cleanup):

```text
PAGE_OK
DOM_OK
SCREENSHOT <Sandbox-local temp path>\smoke_<UUID>.png
NETWORK_BLOCKED net::ERR_FAILED
CLEANUP_OK
```

The test closes its browser/runtime and releases its profile lock in finally,
including validation/start failures. It retries a failed close once using the
existing BrowserSession retry semantics. Persistent shutdown failure returns
SMOKE_CLEANUP_FAILED and never prints success; it does not forcibly remove a
lock or claim a still-running browser was closed. Profile/lock files and test
screenshots remain local; a lock file remaining on disk does not mean its OS
lock is still held. No profile is automatically deleted.

Exit codes: 0 after all checks and cleanup succeed; 1 for validation/test/cleanup
failure; 3 for the launcher's import preflight failure; 130 if the smoke module
is interrupted and cleanup succeeds. Browser exception text is replaced with
fixed stage codes such as SMOKE_DOM_FAILED and SMOKE_NETWORK_FAILED.

Host regression command (uses only fake runtimes and stub CLI modules):

```powershell
& '.venv/Scripts/python.exe' -B -m unittest discover -s tests -p test_sandbox_smoke.py -v
```

Ordinary unittest discovery does not opt into the actual smoke module and
never starts real Chromium through these new tests. No dependencies are added.

## Offline BrowserPort contract check

This addition connects an injected BrowserSession to a concrete BrowserPort
using only fixed synthetic HTML. It does NOT connect FlowEngine to a new backend.
Engine's exact FakeFlowAdapter restriction, Flow models, FakeFlowAdapter,
BrowserSession, JOBS_ROOT and both .wsb files remain unchanged. No RunApproval
snapshot or fake auto-approval is created or reused.

Files for this addition: new app/flow/offline_browser_port.py,
app/flow/sandbox_port_check.py and tests/test_offline_browser_port.py; modified
config/run-sandbox-session.ps1 and this document. Existing tests are preserved.

After normally closing existing browsers, run INSIDE the already configured
Sandbox:

```powershell
powershell.exe -NoProfile -File C:\SunnyAIReels\config\run-sandbox-session.ps1 -PortTest -ApproveBrowserLaunch
```

PortTest requires approval and is mutually exclusive with OpenBlank/SmokeTest.
Do not pass ProfileName: the runner creates a new port_<UUID> profile. Process
checks refuse execution when an existing browser is present. Default prepare,
open-blank and SmokeTest behavior remain unchanged.

### Contract and deliberately restricted data

| BrowserPort method | Offline implementation |
| --- | --- |
| session_active | Active injected session plus owned about:blank fixture/token/CSP |
| is_logged_in | Always False, without probing session authentication |
| project_exists | Only the synthetic offline_fixture project |
| submit | Durable intent, verified text inputs, one synthetic DOM click |
| find_operation | Exact project/key/input evidence; never a submission |
| get_operation | Read-only DOM state and journal identity comparison |
| get_asset | Completed fixture's job/asset identity and fixed PNG hash |
| download | Exclusive local fixture-byte staging write; no network download |
| close | Delegates to the existing session's close/lock-release behavior |

SyntheticPrompt is supplied separately and declares synthetic_only=True.
The hash is SHA256 of UTF-8 `prompt + "\n" + negative_prompt`, matching the
existing ImageRequest conversion convention. It is checked again before intent
persistence, then both textarea values are read back before clicking. Text is
never interpolated into HTML or JavaScript source. Full prompts are not stored
in the journal. The pipeline's other hash convention is not silently accepted.

Only FIXTURE_SETTINGS (model offline-fixture-v1, one image, resolution
fixture-9x16), PROJECT_ID and FIXTURE_REFERENCE_HASH are accepted. Reference
hashes identify no actual source file. Personal-media tasks, real model settings
and arbitrary reference hashes are rejected. The output is a constant 9x16 RGB
PNG fixture, not an AI image, video or Flow result.

The port can only initialize a fresh empty about:blank document and uses a fixed
HTML template. An instance token and exact CSP are checked before operations.
CSP has default-src 'none' and connect-src 'none'. No external URL, fetch,
authentication, cookie/storage access, asset loading or upload is performed.
Existing offline/routing/Service Worker/download settings are never relaxed.
Unlike SmokeTest, PortTest performs no reserved-domain request probe; its network
check verifies preserved launch policy and fixture CSP without external requests.

advance_operation is an extra, explicitly synthetic transition method:
submitted -> generating -> completed, or submitted/generating -> failed.
Reads do not advance states. Completed/failed states cannot be restarted.
Results must match operation key, input hash, project, job ID, asset ID and the
fixed PNG hash. Fixture bytes are written only under SessionRoot/temp, with
exclusive creation and SHA256 read-back validation.

### Persistent submission barrier

The journal lives at `<SessionRoot>\offline_port\journal.json`, with a native
process lock and an initialization marker in the same local directory. Writes
use a same-directory temporary file, flush/fsync and atomic replacement. An
intent is saved BEFORE prompt filling or clicking; the journal contains only
hashes, synthetic IDs and states, not credentials or prompt plaintext.
Journal schema version 2 separately retains last_confirmed_state, so missing or
invalid DOM evidence cannot erase a confirmed generating/terminal state and
later authorize a stale submitted state. Unsupported/older journal schemas fail
closed; they are not silently reset or migrated.

An existing operation key or input identity never causes another click.
Unacknowledged submissions remain intent/unknown and reject resubmission.
find_operation can reconcile exact surviving DOM evidence; it never rebuilds
missing DOM jobs or regenerates them. Missing journal/marker pairs, corrupt
records and inconsistent result identity fail closed. Records are not pruned
automatically. Preserve the same SessionRoot for restart protection.

Persistence covers Python/browser restarts within the SAME Sandbox while its
local disk survives. Closing/discarding Windows Sandbox destroys that disk;
cross-Sandbox deduplication is NOT provided. Preserving receipts on a host or
service would need a separate approved design, not a writable host share added
here. No promise of real Flow idempotency follows from this synthetic journal.

### Expected check results and scope

Successful output includes PORT_CONTRACT_OK, PROMPT_HASH_OK, FAKE_SUBMISSION_OK,
STATE_TRANSITIONS_OK, RESULT_INTEGRITY_OK, DUPLICATE_BLOCKED,
UNCERTAIN_NO_RESUBMIT_OK, NETWORK_POLICY_UNCHANGED, LOGIN_FALSE,
ENGINE_POLICY_BLOCKED, the local fixture PNG path and CLEANUP_OK.

The runner deliberately simulates a lost receipt after a synthetic DOM click,
then proves retry blocking and read-only reconciliation without another click.
Every success marker is printed only after finally cleanup succeeds. The
existing close retry helper is reused; persistent cleanup errors return failure
rather than forcibly removing locks. Profiles/journal/fixture PNGs remain local.

is_logged_in=False intentionally keeps BrowserFlowAdapter's login gate closed.
Engine policy still rejects this port; register_references, adapter job paths,
real login, real prompt transport, live job evidence, video outputs, cost/consent
policy and artifact export remain outside this implementation.

Host regression command (fake DOM/runtime only):

```powershell
& '.venv/Scripts/python.exe' -B -m unittest discover -s tests -p test_offline_browser_port.py -v
```

The current environment has no pytest installation; none is installed by this
work. Tests are unittest.TestCase tests compatible with ordinary pytest
collection, and do not start real Chromium. The new 28-test set and final full
host regression passed; detailed results are recorded below. Fixed HTML
JavaScript passed the installed Node --check parser, without executing script
contents, a Playwright driver or a browser. Actual guest PortTest execution has
not been performed by the agent.

Independent review found a state-history issue in the new port: uncertainty
could discard a confirmed generating/failed state. A regression reproduced both
cases, then last_confirmed_state preservation fixed them. The new 28-test suite
passed in 20.414 seconds after the fix. No existing engine/model/policy contract
was changed. The final full-suite run after this fix passed 338/338 tests;
earlier full runs started before the fix are not the final verification result.

Offline BrowserPort final host validation:

- New test file: **28 passed**, 20.414 seconds. Includes actual local journal
  files and native locks with fake DOM/Playwright runtime; no real Chromium.
- Existing browser/Sandbox modes plus the initial port tests passed 97/97 before
  the state-history review fix. The final full run includes the added regression.
- Final unittest discovery: **338 passed** (310 pre-existing + 28 new),
  431.251 seconds, 0 failures, 0 errors, 0 skipped. Installed FFmpeg was enabled
  for existing synthetic-media checks; no external video service was used.
- Invocation used `.venv/Scripts/python.exe -B -` with an in-memory audit wrapper
  around `unittest.defaultTestLoader.discover('tests')`, PYTHONUTF8=1 and
  SUNNY_TEST_FFMPEG from the existing Get-Command ffmpeg executable.
- All **97 pre-existing code/config/test files** in the preservation baseline
  remained SHA256-identical. The only new code/test files are the two modules
  and one test file named above; only the launcher and this guide were modified.
- The test Python process recorded network/private-asset/browser blocked-event
  counters of 0/0/0. Hooks reject direct browser/Node/Sandbox launches and reads
  of existing private asset files; test launcher children use only stub modules.
  These counters are not an OS-wide audit of every descendant process.
- Python/PowerShell syntax and shared-source credential-pattern checks passed;
  the latter are heuristic. Node --check validated the fixed HTML's script
  syntax without executing script contents or a Playwright driver.
- Actual guest execution of the new PortTest command remains unperformed by
  the agent. No Flow access, login, uploads, online port, video generation
  service, installation or download was performed.

## Runtime paths and environment

The launcher parameters are ProjectRoot, PythonExecutable, PackagesRoot,
ChromiumExecutable, SessionRoot and ProfileName. Paths must be absolute local
drive paths; UNC/device/relative/parent-escape paths, network drives and existing
reparse-point components are refused before Python execution/import. A username
guard prevents accidental host use; it is not a substitute for VM isolation.

The default writable root is `%LOCALAPPDATA%\SunnyAIReels` inside the guest:

| Data | Location |
| --- | --- |
| Browser profile | `<SessionRoot>\profiles\<ProfileName>` |
| Profile lock | `<SessionRoot>\locks\<ProfileName>.lock` |
| Driver/browser temporary files | `<SessionRoot>\temp` |

SessionRoot can be the default root or a descendant. It cannot overlap project
sources, Python, packages or the Chromium directory. Path escapes and redirected
profile/lock/temp paths are refused. Normal session execution creates these
local directories only after explicit browser approval.

The launcher supplies PYTHONPATH (code root plus packages), disables user-site
imports and bytecode writes, redirects cache lookup with PYTHONPYCACHEPREFIX,
clears PYTHONHOME, pins PLAYWRIGHT_NODEJS_PATH to
the packaged driver node.exe, and sets SUNNY_SESSION_ROOT and
SUNNY_CHROMIUM_EXECUTABLE. TEMP, TMP and TMPDIR all point to the local session
temp directory. Environment changes are process-local and restored on return.
Python probe/session child exit codes are propagated; import/preflight failure
is code 3, launcher validation failure is code 1, success is code 0.

Global JOBS_ROOT and planner/identity storage remain unchanged. Unconfigured
host SessionConfig retains jobs/browser_profiles and the existing restrictions.
Only the explicitly configured browser session uses the local root. Its scoped
lock does not relax JSON ledger/default file_lock confinement to jobs/.

Offline context, blocked requests, blocked Service Workers, disabled downloads,
about:blank-only navigation, fresh profiles and explicit launch approval remain
enabled. No credential extraction or host-to-guest network control is added.

## Validation evidence and limitations

Host regression checks use fake browser runtimes. PowerShell subprocess checks
simulate guest path/environment inputs on the host and run prepare only; they
are NOT direct Sandbox tests. Synthetic UNC tests replace filesystem commands
with throwing fakes, so no network path is contacted. A local temporary junction
fixture verifies that redirected source paths are rejected before Python runs.

Latest host unittest discovery with the installed FFmpeg: **338 passed**
(310 pre-existing + 28 offline-port regression tests), no failures/errors/skips,
431.251 seconds. The original
22 browser-session tests are included and unchanged. Audit hooks in the test
Python process recorded zero network/private-asset/browser blocked events.
Additional Windows PowerShell parser and prepare checks passed 2/2. Original
.wsb, planner, identity and existing browser-session test SHA256 values are
unchanged. The earlier Sandbox-path integration record is in
`superpowers/plans/2026-12-08-sandbox-session.md`; the current smoke-test results
are recorded below, without modifying that earlier record.

The user subsequently reported successful guest open-blank execution and an
inline PAGE_OK / DOM_OK / PNG / NETWORK_BLOCKED net::ERR_FAILED check with Python
3.12, Playwright 1.65.3 and Chromium 159.0.8154.6. Those are user-provided guest
results. They are separate from host tests and from direct execution of the new
packaged SmokeTest entrypoint, which the agent has not run inside the guest.

SmokeTest implementation validation:

- New `test_sandbox_smoke.py`: **21/21 passed**, 8.926 seconds, using only fake
  browser runtimes and stub launcher modules. It covers strict approval,
  existing-browser refusal, unique profiles, DOM/PNG/network failures,
  cleanup/lock release, cleanup retry/failure and launcher routing/exit codes.
- Existing browser/Sandbox tests plus new smoke tests: **70/70 passed**,
  25.992 seconds. Existing 22 browser-session tests were not edited.
- Full suite: **310/310 passed**, 434.499 seconds, 0 failures/errors/skips.
  `PYTHONUTF8=1`, `SUNNY_TEST_FFMPEG` pointed to the installed `Get-Command ffmpeg`
  executable, and `.venv/Scripts/python.exe -B -` ran an in-memory audit wrapper
  around `unittest.defaultTestLoader.discover('tests')`.
- Nine protected source/config/test SHA256 values and all 22 existing test/helper
  files were preserved across the run. BrowserSession, state_store, planner,
  identity and both .wsb files were not edited. Only the four approved files
  were created/modified for this addition.
- Test-process audit hooks reject network connect/getaddrinfo/bind, reads of
  existing private asset files, and direct Chromium/Node/Sandbox process starts.
  Recorded blocked-event counters were network=0, private_asset=0, browser=0.
  These hooks monitor the test Python process, not every descendant process;
  launcher stubs and fake runtimes ensure children do not start real browsers.
- PowerShell parser and new shared-source syntax/credential-pattern checks
  passed. Credential-pattern checks are heuristic. Independent read-only code
  review reported no actionable findings.
- No new packaged SmokeTest command was executed in the actual Sandbox by the
  agent, and no real Chromium, Flow, authentication, upload or dependency
  installation was performed during these host checks. Use the documented
  Sandbox command to confirm this packaged entrypoint in the guest.
