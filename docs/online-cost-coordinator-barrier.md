# Coordinator public-writer barrier verification

This stage verifies the existing local-simulation Coordinator. It does not enable
execution, billing, networking, BrowserPort, Flow/Runway or a new writer interface.

## API inventory and lock contract

| API / path | Barrier participation |
| --- | --- |
| coordinate | _coordinate -> _call -> _lock |
| recover | _coordinate(recover=True) -> _call -> _lock |
| settle_local | _call -> _lock |
| coordinate_execution | pure scope validation, then _coordinate -> _call -> _lock |
| mark_execution_pending | _execution_checkpoint -> _call -> _lock |
| mark_execution_consumed | _execution_checkpoint -> _call -> _lock |
| review_execution | _call -> _lock -> _review |
| constructor create=True | _lock before any initial _save |
| get | locked observation, not a record-changing API |
| submit | permanently blocked, no record changes or external dispatch |

Public writers acquire the mandatory common barrier internally. A caller does
NOT need to pre-acquire it. A valid unowned domain permits normal writes only
after that internal acquisition; missing/corrupt/wrong bindings or inability to
acquire must reject the operation. Same-thread outer ownership can reenter.

Order remains common barrier -> Coordinator submission.lock -> short Store lock
(Run Job Lock -> Run Store lock where needed). Job Lock without outer ownership
must not be followed by a Coordinator writer. Cross-domain nesting is forbidden.

## Confirmed gap and minimal production change

Previously a foreign ExecutionStore or a mismatched path in either checkpoint
method raised CoordinationError inside _call's operation. Generic error handling
then persisted manual_review_required on the valid job. Two new tests reproduced
four failures (pending/consumed x foreign domain/retargeted filename), with a
persisted review at Coordinator revision 8 or 9.

The single production change is in _execution_checkpoint:

- Reject a non-OnlineExecutionStore with ONLINE_COST_EXECUTION_STORE_INVALID.
- Catch dependency role/path/domain CoordinationError before it becomes a review
  event; return blocked / ONLINE_COST_EXECUTION_DOMAIN_INVALID without a record.
- Keep native Busy, ExecutionStoreBusy, ambiguous ExecutionStore I/O and genuine
  state/evidence contradictions on their existing error/recovery paths.

Domain validation still uses validate_store and store_guard. No raw DB/file writes,
new public API, skip flag, state edge, schema, approval condition or Controller /
BrowserPort boundary changes were introduced.

## Verification matrix

All seven writers receive valid operation-specific preconditions. Tests do not
confuse an invalid phase/input denial with barrier enforcement. Matrix cases cover:

- Missing/corrupt domain, wrong outer domain, retargeted Coordinator and three
  dependency bindings, barrier open failure and Job Lock inversion.
- Normal automatic acquisition and same-thread explicit outer reentry.
- Two actual threads: first writer paused at persistence while the contender
  must return Busy without changing any stored record.
- Actual spawned Python processes for EACH of the seven APIs. The child opens
  stores before the owner takes the barrier, so Busy is proved at the API call,
  not merely during constructor setup. Exactly one writer advances the checkpoint.
- Save failure before/after commit, retained checkpoint readback, and a separate
  thread reacquiring both the common barrier and submission lock after failure.
- Checkpoint ExecutionStore type/domain/role-path rejection without a review or
  foreign get call; I/O and Busy retain their existing recovery classifications.
- Low-level _save, _append and _review cannot persist without barrier ownership;
  submit is blocked with network/process entrypoints guarded in its test.

Expected successful Coordinator revisions are checked explicitly: intent 7,
pending 8, consumed 9, review 8, local settlement 9. Budget and Run state are also
checked, including exactly one SQLite consumption only for the consumed case.

Cross-store commits are NOT atomic. In recover(), Ledger.reserve can commit before
the next Coordinator save. Failure there must retain reserved cost/revision 1,
Coordinator reservation_pending and a prepared Run. Contention snapshots are taken
at the owner's paused checkpoint; they never erase an owner's legitimate earlier
Ledger commit. Tests explicitly verify these partial-success boundaries.

## Trust and remaining limits

All current public persistent paths funnel through _lock and _save. No unguarded
public record writer was found. _save requires existing writer ownership; private
helpers are not authorization APIs for untrusted callers. Trusted in-process code
can access internals, and raw file writers/obsolete binaries/ACL administrators
are outside the cooperative barrier. Native file locks do not authenticate human
consent or billing evidence. Read/lock-file side effects are not record mutations.

Tests use temporary isolated domains and TEST_CREDIT only. No actual cost,
Chromium, Sandbox, network, service or user media is used. OS ACL attacks, hostile
file replacement, power loss and actual Sandbox execution are not certified.

## Commands and results

```powershell
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -p test_online_cost_coordinator_barrier.py -v
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -q
```

Focused and full Host results and SHA-256 comparison follow after completion.

## Focused Host verification

- Before production change: two tests / four subcases failed as expected because
  foreign-domain/path checkpoint requests persisted manual-review records.
- Final focused suite: 12 passed, zero skipped/failures/errors, exit 0,
  216.320 seconds. Thread and actual child-process matrices each cover all seven
  public writers. No record changes from a rejected contender were observed.
- An intermediate 10-test run exposed two test assumptions that incorrectly
  treated recover() as cross-store atomic. Assertions now verify the preserved
  Ledger reservation and paused Coordinator checkpoint explicitly; no production
  behavior was changed to hide that legitimate partial commit.
- SHA-256 task-start comparison: exactly one existing source file changed;
  the other 156 existing files remain unchanged. Two files were added (tests/doc).

| Existing file | Before SHA-256 | After SHA-256 |
| --- | --- | --- |
| app/flow/online_cost_coordinator.py | 5889a7596bc1992142965a94fb0e6034cdaa877317b350c439ba12e32015f20e | 6280034ba0b840c6b083a9c206fd4e599dca7c72d80551d39968d8a7d73d48ce |


## Durable regression started

```json
{"command": ["D:\\dev\\AI\\Sunny-AI-Reels\\.venv\\Scripts\\python.exe", "-B", "-m", "unittest", "discover", "-s", "tests", "-q"], "source_files": 158, "started": "2026-12-11T08:55:06.521002+00:00"}
```


## Durable full regression result

```json
{"elapsed_seconds": 1533.938, "errors": 0, "exit_code": 0, "failed_tests": [], "failures": 0, "finished": "2026-12-11T09:20:40.294989+00:00", "passed": 976, "skipped": 20, "source_additions_during_run": [], "source_changes_during_run": [], "summary": "OK (skipped=20)", "total": 996}
```

## Final verification

- Complete regression: 996 total, 976 passed, 20 skipped, zero failures/errors,
  exit 0. Completed 2026-12-11 09:20:40 UTC; preserved result inspected after
  environment resumed on 2026-12-14. No inference from a vanished process was used.
- All 158 non-report source/config/test/doc files stayed unchanged during that
  run. Current SHA-256 recheck confirms the recorded Coordinator and new test
  hashes, with one existing file modified, 156 existing files unchanged, and two
  additions. The report itself receives these verification notes.
- All seven public writer paths retain mandatory internal barrier acquisition;
  missing/invalid bindings or failed acquisition cannot persist a record. Exact
  valid phase/revision and budget/consumption readbacks were checked per API.
- Separate spawned-process and two-thread matrices each exercised all seven
  APIs at a persistence checkpoint, without a constructor-only contention shortcut.
- Existing Fake/Offline, Controller, BrowserPort and Store regressions completed;
  their source, approval boundaries, state formats and .wsb settings are unchanged.
- No real external API submission, network, Chromium, Sandbox, AI generation,
  user media access/upload, payment or real cost operation was executed.
- Not verified: actual Sandbox execution for this revision, hostile filesystem/
  ACL manipulation, power loss, old binaries/raw-file writers and cross-machine
  coordination. Cooperative barrier ownership is not caller authentication or
  cross-store atomicity. No automatic retry/submission feature was added.
