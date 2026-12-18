# OnlineBrowserPort authority boundary

This stage protects local/surrogate dispatch only. No external service submission,
online runtime, browser execution during Host tests, network access or billing is
enabled. Fake/Offline and Controller semantics are unchanged.

## Construction and ownership

Pass `barrier=domain` explicitly when constructing OnlineBrowserPort. None/missing
bindings are rejected; the Port never discovers or initializes a default domain.
Both approval_store and run_store must match their exact roles in the supplied
domain. Construction acquires the barrier and verifies the current manifest and
Store path bindings; every authorized operation repeats those checks. Another
Store instance for the same bound path is allowed; a different domain is not.

The existing local diagnostic entrypoints retain their initialized
local_diagnostic barrier and pass it to the Port. Test fixtures retain their
isolated test barrier. No user stores or Sandbox settings are migrated/reset.

## Lock and approval sequence

For each authorized action, within the Port's existing instance mutex:

1. Acquire the common domain barrier, before the short Job Lock.
2. Verify ApprovalStore/RunStore bindings in that domain using existing public
   barrier helpers (same-thread reentry).
3. Acquire the Job Lock; read and verify prepared revision 1 and immutable plan,
   job and approval identities.
4. Call existing Runner/Preflight and permission-specific checks. No successful
   approval is cached as a future grant.
5. Keep BOTH barrier and Job Lock through the last approval check, runtime factory,
   runtime start/request/capture, post-call checks and success-result construction.
6. Release the Job Lock, then barrier. A failure while exiting cannot yield the
   previously constructed success result.

The separate Session Lock remains a lifetime ownership lock; it is not a writer
barrier and is retained only until cleanup completes. Local profile locks retain
their existing lifecycle. close() remains unconditional local cleanup, even after
revocation or a missing/inaccessible domain. session_active() is a local liveness
query, not approval or submission authority.

Public approval writers in another thread/process cannot successfully revoke or
change revision between the final check and the runtime call. They receive Busy
while this boundary is owned; that failed attempt is NOT a completed revocation
and is not queued. A caller must explicitly retry. A revocation committed first
is observed and the runtime factory/request is not invoked.

Pre-dispatch contention is retryable. A call already issued is never advertised
as safe to replay merely because a later check fails. Unexpected pre-call or
runtime failures release short locks and attempt local cleanup; cleanup failure
retains existing session ownership for explicit close retry. Reverse Job Lock ->
barrier acquisition fails closed, while an already-owned same domain can reenter.

## State contract

| State / evidence | Permitted by this Port |
| --- | --- |
| prepared, Run revision 1, matching approval and plan | Approved metadata surrogate operations; separately approved offline local fixture runtime |
| submitted_unknown, Run revision 2 (Controller local intent) | Rejected; not a browser/session authorization |
| Other Run states/revisions or conflicting bindings | Rejected |
| ExecutionContract attempt_consumed | Bookkeeping only; no permission is derived from it |
| closed Port | Cleanup can be repeated; new action requests remain closed |

There is no Controller-to-BrowserPort submission bridge. Controller still returns
executed=false/submission_allowed=false; simulated Port calls return executed=false.
The existing LocalPlaywrightRuntime result can report its driver launch as executed
while remaining offline. Host tests replace the driver and never launch Chromium.

## Trust limits

The barrier serializes participating current public writers, not raw-file edits,
obsolete programs, malicious in-process callbacks or ACL administrators. Trusted
same-thread callbacks can reenter writers; existing post-call checks detect a
changed grant but cannot undo a dispatched call. Do not run untrusted factories.
Wall-clock expiry can still occur during an operation; this stage does not grant
an execution lease or promise cancellation of already issued work. Cross-store
atomicity, remote exactly-once delivery, authenticated consent, hostile backup
rollback protection and production service connectivity remain out of scope.

## Verification

Before production changes, three new tests failed as intended: unbound constructor
was accepted, a concurrent revoke succeeded after the final gate, and a revoke
succeeded during success-result construction. After the change, event-based
tests require Busy during those windows and successful revoke after close.

```powershell
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -p test_online_browser_port_boundary.py -v
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -q
```

All new test data lives in isolated temporary directories. Fake drivers are used
for LocalPlaywrightRuntime; no browser, network or user media is used. Final test
counts and source SHA-256 comparison follow after regression completion.

## Host focused results

- RED before implementation: 3 expected assertion failures, including an actual
  successful concurrent revoke in both previously unprotected windows.
- New boundary suite: 24 passed, zero skipped/failures/errors, 28.143 seconds.
- First combined Port run exposed 3 lock-order failures and 5 permission-subtest
  errors. Existing test fixtures were corrected to acquire the outer barrier first
  and keep Approval/Run in the same test domain. Original permission-denied and
  retry/ownership assertions remain. All four affected test methods then passed
  (7.776 seconds); complete final discovery follows below.
- Existing files changed: Port, two local diagnostics (explicit argument only),
  and two Port test files. Other 150 existing files are unchanged by SHA-256.

| Existing file | Before SHA-256 | After SHA-256 |
| --- | --- | --- |
| app/flow/online_browser_port.py | c0714f82329db76788cf1b7ecef93c8a5897ede6b681bf5a92d9b806d51c115f | 29786c76092ff7cee9fcbb0e2a6a6ebf726d729285de8057b1b79d23da486e4a |
| app/flow/playwright_runtime_check.py | 3e41dac48bfc41745128da91556807d0eb9ceedcae99ba950d0925d24f6f6220 | 951b6642d6c88944d0d730439d657e3fd7e2e8008bf0c658835aa3a9e89df6fb |
| app/flow/playwright_runtime_failures.py | 7915cd70624cba5e92a9edd5cbcdc3645e337b136b1f8d89ec32134653306746 | 5e69eac223f1edf9e316a0719af6411f64069434ade11df8854a2c7e36035e01 |
| tests/test_online_browser_port_concurrency.py | ac710cc440fa6fffe9cde61cc51c63783e0c6c14a6a2f2a3867493867ce2d601 | 485417568cd8195da85574014a05d18c56fee41a60931686c198a64a2f173908 |
| tests/test_online_browser_port.py | 89a918c9e9764ccd90bd23e8d867d70410ce9bc63368003c45a0972c89abc36f | 747b76b886643454e3d65664d4b10dbcbd809e35b3ec434aac89baf49e5bdf92 |


## Durable regression started

```json
{"command": ["D:\\dev\\AI\\Sunny-AI-Reels\\.venv\\Scripts\\python.exe", "-B", "-m", "unittest", "discover", "-s", "tests", "-q"], "source_files": 156, "started": "2026-12-11T08:07:26.871661+00:00"}
```


## Durable full regression result

```json
{"elapsed_seconds": 1514.781, "errors": 0, "exit_code": 0, "failed_tests": [], "failures": 0, "finished": "2026-12-11T08:32:41.666358+00:00", "passed": 964, "skipped": 20, "source_additions_during_run": [], "source_changes_during_run": [], "summary": "OK (skipped=20)", "total": 984}
```

## Final verification

- Full Host discovery: 984 total, 964 passed, 20 skipped, zero failures/errors,
  exit 0, 1514.781 seconds. This includes all 24 new boundary tests and the existing
  Port/concurrency/local-driver/Controller/Barrier/Fake/Offline regressions.
- All 156 source/config/test/non-report-doc files stayed unchanged throughout
  this complete run. Final task-start SHA-256 comparison confirms exactly five
  existing files modified, 150 existing files unchanged, and two new files.
- ApprovalStore, RunStore, Barrier, Controller, Preflight, Policy, Ledger,
  ExecutionStore/Contract, Fake/Offline and .wsb settings were not changed.
- Event-based races observed Busy during the final factory/request/driver/capture
  checks and success-result construction, then successful revocation after close.
  Revocation/revision changes committed before start prevented factory invocation.
- No real Chromium/Playwright driver, Sandbox, external network, service request,
  AI generation, real cost or user-media access was executed. Local Runtime tests
  use injected drivers; their result flags are not evidence of an actual browser.
- Not OS-tested here: updated diagnostics inside an actual Sandbox, adversarial
  ACL/path replacement, power loss, obsolete writers or cross-machine locking.
  Clock expiry during a call, trusted same-thread writer reentry and failed-Busy
  revocation retry semantics retain the limits described above. No external
  Controller submission connection was implemented.
