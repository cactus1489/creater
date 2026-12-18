# Playwright session preparation

Approved scope: prepare a session boundary and offline tests. Do not launch a
browser, access Flow, log in, install packages, inspect credentials or change
existing adapters, ledgers and pipeline behavior.

## Design

Add app/flow/browser_session.py as a separate session owner, not an enabled
BrowserPort. Reuse existing jobs-confined OS locks and identifier validation.
The configured profile is jobs/browser_profiles/<name>, already gitignored.
No arbitrary profile directory, executable, Chromium arguments or remote browser
connection is accepted. Refuse existing profiles in this preparation phase to
avoid inspecting credentials or restoring previously opened remote tabs.

prepare is read-only. open-blank requires explicit browser-launch approval and
an already installed Playwright runtime; it never installs/downloads anything.
Launch headed with offline=True, service_workers=block, downloads disabled;
abort routed requests and allow only about:blank navigation. Never invoke it
during this task. Runtime imports are lazy and replaced by a fake in tests.

Manual login is a state/interface only at this stage: it requests user action,
does not navigate or enter credentials. The default login probe returns unknown
because no real Flow DOM has been inspected. Future approved read-only probes
can report authenticated/needs_login/expired/auth_required; errors are safe
codes. No cookies/storage_state/traces/HAR/screenshots are read or exported.

A persistent browser profile can contain browser-managed authentication after
a future login. This task does not create one or grant that future permission.
Actual login/profile reuse/Flow navigation remain disabled pending approval.

## Steps

1. Write failing tests: path confinement/default profile denial, read-only CLI,
   explicit launch approval, exact safe launch options, close/partial failure,
   unknown/expired/auth-required states, redacted errors, no Flow navigation,
   profile locking and no credential method calls. Fake runtime only.
2. Implement the session module and safe CLI, leaving old modules unchanged.
3. Run new tests, related Flow tests and all existing tests with installed
   FFmpeg and UTF-8. Deny network and private assets except fresh test fixtures.
4. Compare old Python/JSON/MP4 hashes and record results. Add usage documentation
   to this file; no dependency or installation changes.

## Baseline

Python 3.12.13; project dependencies=[]; no playwright, pytest-playwright, pyee
or greenlet installed in .venv. Old Python/JSON/MP4: 144 files, aggregate digest
16079FA90CA45426292629D52661CA49E9F37BD6028C2DAD62EEB23637BEE1EF.

## Official references

- https://playwright.dev/python/docs/api/class-browsertype
  Separate user-data directory; Chrome default profile automation unsupported.
- https://playwright.dev/python/docs/api/class-browsercontext
  Offline context and request interception; block service workers for routing.

Review focus: startup without approval; profile traversal/junctions; failure
halfway through launch; secret-bearing runtime exceptions; unknown login never
treated as authenticated. Browser-network controls are defense in depth, not
an OS-level network sandbox.

## Execution notes

- Added 22 fake-runtime session tests. Verified initial missing-module failure,
  implemented session ownership, then added regressions for CLI close exit code
  and double shutdown failure. Both regressions failed before their fixes.
- Failed shutdown now retains runtime/context handles and the profile lock for
  another close attempt; uncertain shutdown reports session_error.
- New tests passed in 0.268 seconds under the corrected audit harness. Existing
  Flow adapter/engine/status tests: 74 passed in 11.069 seconds.
- The first full-suite audit harness mishandled Windows subprocess.Popen audit
  events where executable=None. It caused 78 errors and one dependent failure;
  it did not identify production failures. Corrected the harness to inspect the
  executable or quoted command line safely, verified FFmpeg -version and the
  new tests, then reran the full suite. Existing tests were not changed.
- Added user instructions in README.md. Project dependencies and old Flow
  modules/ledgers are unchanged. Only prepare was actually executed, showing
  playwright_installed=false, login_state=unknown and browser_started=false.

## Final verification (2026-12-03)

- Full suite: 262 passed (240 existing + 22 new), 438.124 seconds, no skips.
- Audit counters: network=0, existing private asset access=0, browser starts=0.
- Existing Python/JSON/MP4 snapshot: 144 files unchanged; digest still
  16079FA90CA45426292629D52661CA49E9F37BD6028C2DAD62EEB23637BEE1EF.
- Actual jobs/browser_profiles directory was not created. Temporary jobs/output
  test roots remaining: 0. Existing real photos/voice were not read or hashed.
- New files: browser_session.py, test_browser_session.py, this plan.
  Modified: README.md only. No dependency, adapter, ledger or pipeline changes.
- No actual browser/Flow/login/upload/generation/credit operations occurred.

## Usage

Read-only now (verified):

```powershell
python -B -m app.flow.browser_session prepare --profile-name sunny --manual-login
```

Future explicit blank-browser execution, after separate package/browser
installation approval; not executed during this task:

```powershell
python -B -m app.flow.browser_session open-blank --profile-name sunny_blank_001 --approve-browser-launch
```

The command above cannot access Flow or perform login. Missing SDK returns
PLAYWRIGHT_NOT_INSTALLED; missing browser/runtime launch failures use safe
codes. No auto-install fallback exists. Enter closes the CLI-owned resources.
Real UI authentication probing, profile reuse and Flow navigation still need
separate approval and implementation.
