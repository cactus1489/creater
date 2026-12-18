# Sandbox session implementation plan

> **For agentic workers:** Use superpowers:executing-plans inline. Follow TDD and verification-before-completion.

**Goal:** Run the existing offline browser session from read-only Sandbox mappings.

**Architecture:** Keep global JOBS_ROOT and identity/planner storage unchanged. Opt-in session paths are confined to LOCALAPPDATA/SunnyAIReels; only browser-session locks accept that explicitly validated root. A PowerShell launcher configures a child Python process and defaults to read-only prepare.

**Tech Stack:** Python 3.12, unittest, PowerShell, installed Playwright 1.65.3 and Chromium revision 1255.

**Spec:** User-approved design in this conversation, including the seven additional conditions approved on 2026-12-08. Work in the existing project directory; no worktree, staging, commits, installations or external services are authorized.

## Global constraints

- Preserve config/chromium-offline.wsb byte-for-byte. Create chromium-offline-project.wsb instead.
- Scan app/config before sharing. Report real credential findings without printing their values and do not share on a finding.
- Share only app/config plus existing Chromium/Python/packages mappings, all read-only. Preserve all other settings including clipboard Enable and networking Disable.
- No global JOBS_ROOT, planner/identity storage, existing test, profile reuse or approval-policy changes.
- No actual browser start, Flow, login, network, upload or dependency installation during implementation validation.
- Distinguish host validation from unperformed guest validation.

## Files and interfaces

- Modify app/flow/browser_session.py: SessionConfig.from_environment(profile_name), optional session_root/executable_path; profile_path/lock_path/temporary_path and confined local-path validation. Default SessionConfig behavior is unchanged.
- Modify app/flow/state_store.py: file_lock(path, *, root=None). Default confinement remains jobs_path; explicit root is limited to the calling session's validated subtree.
- Create config/run-sandbox-session.ps1: parameterized runtime paths, Sandbox-user guard, prepare default, explicit OpenBlank AND ApproveBrowserLaunch switches, child-only environment and exit-code propagation.
- Create config/chromium-offline-project.wsb: preserve original tree; append app -> C:\SunnyAIReels\app and config -> C:\SunnyAIReels\config mappings.
- Create tests/test_sandbox_session.py and tests/test_sandbox_launcher.py. Existing tests remain unchanged.
- Create docs/sandbox-session.md with commands and verification limits.

## Review focus

1. Relative, UNC, escaped or redirected runtime paths must fail before writes.
2. Shared source/runtime paths cannot receive profiles, locks, temp files or bytecode.
3. Prepare and import validation must not start a driver or create directories.
4. Explicit approval remains a strict boolean; PowerShell requires both launch switches.
5. Runtime/close failures release or preserve locks exactly as before, with fixed errors.

## Tasks / progress

- [x] Read approved source/config/test contracts; baseline browser tests 22/22.
- [x] Initial text scan over a 62-file tree found no credential-pattern candidates or redirects; 19 pre-existing .pyc files required separate review. Final review covers 45 text files and all 19 .pyc files as data. No credential candidates. Heuristic inspection is not a guarantee of absence.
- [x] Add regression tests and observe intended RED failures (missing SessionConfig API and launcher/config files; UNC validation; TMPDIR confinement).
- [x] Implement confined session paths and scoped lock; old session 22/22 and initial new session tests 17/17 passed.
- [x] Add launcher and copied configuration; parser, host prepare simulation, mapping and original hashes verified. New regression set grew to 27 tests after review.
- [x] Run all existing tests with installed FFmpeg and no external services; independent review finding fixed and regression-tested.
- [x] Document command results and guest verification limits in docs/sandbox-session.md.

## Preserved baselines (SHA256)

- config/chromium-offline.wsb: 7bec5d3b519ae0426f11c706525d14c08924ac6cdf825073ed8a16b052625b64
- app/identity/store.py: 1447b93ec7c76fa2a6adf85a0a4e6ae473b70849c1090c630ccc3e3e54b58070
- app/planner/reel_plan.py: f6a780faa71dfdea47c99b1d22c5e5fe64d62bacbf097d0712306560e23cf4a6
- tests/test_browser_session.py: 19002e63dcd40b8473fbb3c8c7f56c278e121cd6839361dc701bf4bcdc50a393

## Execution notes

Approved native execution continues without another approval gate. User requires existing workspace and no commits; git-worktree/commit automation is inapplicable. A separate final review will focus on the five risks above. Host-only subprocess simulation never constitutes Windows Sandbox execution.

- Independent reviewer sandbox_review identified one Important issue: unchecked runtime paths could be probed before validation. Added lexical validation of every input before filesystem probes and component-by-component reparse checks. Synthetic UNC tests replace Test-Path/Get-Item with throwing fakes; a local junction fixture proves refusal before execution.
- The first full host run: 287 tests, 7 failures, 0 errors/skips. Failures were all new launcher checks caused by a PowerShell condition-line parser error. Corrected the condition; subsequent 27-test Sandbox suite passed. Original tests were not changed.
- Existing TMPDIR must also be confined; watched its regression fail, then set and validate TEMP/TMP/TMPDIR consistently.
- Import checks verify actual module origins, preventing fallback to unrelated installed packages. Default prepare does not start a Playwright driver or create local storage.
- Four existing .pyc files differ from current source. Reviewed bytecode strings and direct credential assignments statically without execution; no credential candidates. Preserve caches and ignore shared cache lookup by setting local PYTHONPYCACHEPREFIX with -B. The host prepare test failed before this prefix was set, then passed after setting it. Guest validation remains unperformed.
- Original config, planner/identity and original 22-test source hashes verified unchanged after implementation. No staging/commit or persistent host configuration changes.

## Final verification

- Full host unittest discovery: **289 passed**, 0 failures, 0 errors, 0 skipped, 439.891 seconds. Includes all **262 existing tests** (the original browser-session 22 included) and **27 new regression tests**.
- Invocation: existing `.venv/Scripts/python.exe -B -` with an in-memory audit wrapper around `unittest.defaultTestLoader.discover('tests')`; PYTHONUTF8=1 and SUNNY_TEST_FFMPEG set to the installed `Get-Command ffmpeg` executable. No installation/download commands.
- Audit hooks reject socket connect/getaddrinfo/bind, opening existing private asset files and direct browser/Node/Sandbox subprocess starts. Recorded blocked-event counters: network=0, private_asset=0, browser=0. Hooks monitor the test Python process; these are not claims of OS-level auditing of every descendant process.
- Additional host checks using Windows PowerShell (`C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe`): parser and prepare-import simulation **2/2 passed**, 3.214 seconds. Default regression suite used installed pwsh. Neither check launched a browser.
- Final content review: 45 text files plus 19 pre-existing bytecode files; zero credential-pattern/literal candidates; four stale bytecode files preserved and bypassed by local cache-prefix configuration. No filesystem redirects found in app/config.
- Copied XML parses and preserves every original non-mapping setting and the original three mappings. Five host folders exist; all five mappings ReadOnly=true. No project-root mapping or LogonCommand. Clipboard Enable preserved.
- Host prepare verifies module and package origins, configured Chromium path, sandbox-local profile/lock/temp paths and local cache lookup. It creates neither session directories nor source bytecode.
- Independent review: one Important unchecked-path issue; fixed with all-input lexical validation, reparse checks and failing-then-passing regressions. No deferred reviewer findings.
- **Not performed:** new launcher inside a real Sandbox, real Chromium startup under Playwright, Flow/login/upload or external network. Guest execution-policy and mapped-runtime DLL loading remain to be confirmed manually with the documented prepare command.
