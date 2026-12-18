# Internal OnlineExecutionController

This stage integrates local stores only. Every ControllerResult has immutable
executed=false, submission_allowed=false, simulated_only=true properties. There
is no submitter, BrowserPort, transport, process launcher, payload reader, download,
generation, settlement or refund call. Production-purpose domains are refused;
v1 operates only in explicit test/local_diagnostic domains. It must not consume
identifiers in a real paid execution environment.

## Existing API changes required for correct integration

- OnlineApproval v1 had no approved monetary scope. V2 explicitly adds canonical
  approved_max_cost, approved_currency and generation_spec_hash. V1 JSON retains
  its original fields/bytes and remains readable; no records are migrated or
  promoted. V1 cannot authorize Controller accounting. V2 is still a local record,
  not proof that a human actually approved it, a price quote or a payment mandate.
- OnlineCostCoordinator adds coordinate_execution, mark_execution_pending,
  mark_execution_consumed and review_execution public methods. They use its
  existing barrier -> submission lock -> Store API order. Immutable execution
  scope is saved in the FIRST bound event, before any reservation. Its new scoped
  records carry execution_scope and execution_revision; legacy records omit these
  fields and retain their original serialization. Parsing accepts only the exact
  legacy or scoped field sets. Old binaries cannot interpret new scoped records
  and must not concurrently write this managed data.
- Legacy coordinate/recover/settle_local cannot adopt or modify scoped Controller
  records. The existing local-simulation behavior for unscoped records is retained.
- Barrier exposes read-only domain_id and purpose; lock/domain semantics unchanged.
- Runner, Preflight/Policy generation blocks, RunStore, CostLedger,
  ExecutionContract, ExecutionStore schema/CAS/UNIQUE and Sandbox settings unchanged.

## Inputs and construction

Explicitly initialize a non-production barrier domain and all five Store roles
using their existing public setup APIs. The Controller NEVER creates missing DBs,
initializes user stores, discovers defaults or changes JOBS_ROOT.

```python
controller = OnlineExecutionController(
    barrier=barrier, approval_store=approvals, run_store=runs,
    ledger=ledger, coordinator=coordinator, execution_store=executions,
)
result = controller.execute(request)
observed = controller.inspect(request)
reconciled = controller.recover(request)
```

ExecutionRequest contains:

- cost_binding: existing CostBinding (local_simulation), with plan/request scopes,
  online job, logical operation, fixed approval revision, money and currency.
- execution_binding: existing immutable ExecutionBinding, with the same identities,
  a unique caller-supplied attempt ID, reservation reference and specification hash.
- generation_spec_json: canonical, <=16KiB JSON with exact root fields
  schema_version=1, plan, request, settings. Plan/request must equal the supplied
  models; settings must be a JSON object. SHA-256 of these exact canonical bytes
  must match both ExecutionBinding and latest Approval v2. This is a declarative
  specification check, NOT verification of future transmitted material bytes.

Use reservation_reference(domain_id=barrier.domain_id,
ledger_directory=ledger.directory, cost_binding=cost_binding) for cost_reservation_id.
It deterministically binds domain, explicit Ledger location, Ledger job and cost
binding ID. It is NOT a native Ledger reservation identifier or new reservation
authority. Reservation amount, approved maximum and currency must match exactly;
no float money, currency conversion, inferred prices or guessed paths.

The caller must retain the same canonical request for restart/inspection. No
generation specification is reconstructed from user files. No raw specification,
prompt, file path or exception text appears in result models.

## One outer critical section

execute/inspect/recover hold the common barrier from entry through final result
construction. All injected Store paths must match their roles in that exact
domain. Public writers reenter it, never skip it. No Job Lock is acquired directly
by the Controller. Coordinator releases submission.lock before SQLite consumption.

1. Validate domain purpose, bindings, request identity, canonical specification,
   reservation reference, max cost and currency.
2. Call existing run_online_prepare validation-only, which calls Preflight and
   Policy. Read the same fixed approval revision and require V2 cost/spec scope.
   Actual generation actions remain denied by the existing policy gates.
3. Verify the existing execution DB; observe all Store states via public APIs.
   Existing consumed/partial records are never treated as a fresh attempt.
4. For a fresh execution, call run_online_prepare with RunStore to register/reuse
   an exact prepared revision-1 Run. An otherwise empty exact prepared Run is
   preparation metadata, not an existing submission attempt.
5. Call coordinate_execution. It persists bound scope and pending checkpoints,
   reserves local budget, rereads it, marks local accounting intent and records
   Run submitted_unknown. No remote request is implied.
6. Validate owned Ledger history: reserved rev1 -> submission_unknown rev2, stable
   binding/reservation reason, Run identity/state/revision and Coordinator links.
7. Build a NEW contract from verified historical facts: prepared/rev1/ledger1 ->
   reserved/rev2/ledger1 -> submission_intent/rev3/ledger2. Register via Store API.
   A previously restored unconsumed contract is not rebuilt or resumed.
8. Persist Coordinator execution_consumption_pending with observed contract rev3.
9. Re-run approval/cost checks including expiry immediately before consumption;
   reread/compare all bindings, intended states and revisions under the barrier.
10. Call ExecutionStore.consume_attempt, its existing atomic CAS/UNIQUE transaction,
    producing attempt_consumed rev4. No caller recovery flag is changed.
11. Call mark_execution_consumed. Coordinator independently reads the actual
    ExecutionStore contract through its public get API before acknowledging it.
12. Requery linked state and return internal_consumed. Run remains submitted_unknown;
    neither submitted_confirmed nor completed is fabricated.

Each participating writer is serialized. A successful revoke BEFORE Controller
ownership denies the request. A competing revoke DURING ownership returns Busy
and has not taken effect; it needs explicit retry after release. No cancellation
priority queue or in-flight remote recall is claimed. Trusted same-thread reentry
is supported; this is not a sandbox against malicious monkeypatches/callbacks.

## States and recovery

| Situation | Response and allowed recovery |
| --- | --- |
| No state written | denied/not_started; no reservation/consumption claimed |
| Exact prepared Run alone | Can prepare the still-new operation; no prior contract/attempt exists |
| Partial Coordinator/Ledger/Run or unconsumed contract | recovery_required; recover sends to manual review, NEVER calls consume |
| SQLite committed but link pending | consumed_link_pending; recover only repairs Coordinator link after verifying committed consumption |
| Complete existing consumption/link | already_consumed, duplicate=true; no reserve/consume repeated |
| Link repaired after restart | consumed_reconciled, duplicate=true; no new attempt permission |
| Conflicting evidence/states | manual_review_required; preserve cost and known consumption |
| Unable to read authoritative outcome | outcome_unknown, attempt_consumed=null; inspect/recover later, never infer unused |
| Commit complete but method acknowledgement lost | Requery determines consumed/link state; never classify reused success as fresh authority |
| Barrier exit failure after mutations | outcome_unknown; commit might already be durable |

retryable refers only to explicitly reported pre-operation lock contention; it is
never permission to submit or repeatedly consume. recovery_available means local
inspection/reconciliation/manual review, not automatic continuation. A displayed
manual_review_required response does not prove a review record was persisted;
manual_review_persisted explicitly distinguishes that outcome.

Each JSON file and SQLite DB commits independently. Pending markers and rereads
support reconciliation; the barrier does not make cross-store writes atomic.
Wrapped ambiguous SQLite I/O is preserved as recoverable rather than automatically
turning it into a permanent contradiction. Confirmed consumption remains consumed
even when linking fails. Reservations are not released or settled by Controller.
If approval expires/revokes, execute/recover deny new mutation; inspect can still
report local facts without implying current approval. Failed/inconsistent records
are never deleted, reset, assigned new attempt IDs or automatically resubmitted.

## Tests and limits

```powershell
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -p test_online_execution_controller.py -q
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -q
```

Tests use real isolated file stores/SQLite/native barriers, synthetic metadata,
bounded events and actual spawned Python processes. A test-only child calls
os._exit immediately AFTER real consumption, then a new Controller reconciles the
link. Other failures use tests' monkeypatches around Store APIs/persistence; there
are no fault-injection switches in production. No Chromium/network/service runs.

Not implemented: real user-consent issuance/authentication, verified service prices,
production Controller, transmitted-payload verification, external dispatcher,
remote query/receipts, real billing evidence/settlement, video generation/download,
Pipeline wiring or cross-machine control. No remote exactly-once guarantee, power-
loss durability certification, hostile DB rollback protection, ACL configuration,
async-task ownership or actual Sandbox validation is claimed. Final Host test
counts and before/after SHA-256 results follow after complete regression.

## Durable regression started

```json
{"command": ["D:\\dev\\AI\\Sunny-AI-Reels\\.venv\\Scripts\\python.exe", "-B", "-m", "unittest", "discover", "-s", "tests", "-q"], "source_files": 154, "started": "2026-12-11T07:02:05.969436+00:00"}
```

## Durable full regression result

```json
{"elapsed_seconds": 1375.953, "errors": 0, "exit_code": 0, "failed_tests": [], "failures": 0, "finished": "2026-12-11T07:25:02.046538+00:00", "passed": 940, "skipped": 20, "source_additions_during_run": [], "source_changes_during_run": [], "summary": "OK (skipped=20)", "total": 960}
```

## Final Host verification (2026-12-11)

- Final full discovery: 960 tests, 940 passed, 20 skipped, zero failures/errors,
  exit code 0. All 33 new Controller tests ran successfully within this discovery.
- Earlier focused Controller verification: 32 passed; the final additional
  tri-state result test passed separately. The full run above validates all 33
  together against the final source. Interrupted/unobserved runs are not counted.
- Real child-process tests cover one winning consumer and process termination
  immediately after consumption, followed by link-only recovery. No claim of
  operating-system power-loss durability or external exactly-once delivery.
- SHA-256 comparison with the task-start inventory found only three modified
  existing files (Approval model, Coordinator, Barrier); 149 other existing
  source/config/test/doc files were unchanged at that comparison. Subsequent
  changes were confined to the new Controller/test/doc. The final whole run
  independently verified all 154 non-report files stayed unchanged throughout.
  The report itself is excluded because the test helper appends its result here.
- Existing datasets, Pipeline runs, artifacts and Sandbox settings were not
  initialized, migrated, deleted or rewritten. Tests use isolated temporary data.

Final SHA-256 (source/test files; this report changes when results are appended):

| File | SHA-256 |
| --- | --- |
| app/flow/online_approval.py | 26b4d333b2e445cec4efe4ba5acd193cb780227aa4d21018eb17686e3b3fefbc |
| app/flow/online_cost_coordinator.py | 5889a7596bc1992142965a94fb0e6034cdaa877317b350c439ba12e32015f20e |
| app/flow/online_execution_barrier.py | efaf81bd1ec216bf6fc8964d80d2c9668122c44300a79139890c957ca945a61f |
| app/flow/online_execution_controller.py | 40bcb003f327e616ee4a08cbe0eded1cb8152f62c782b4715de649ed0fa2da9e |
| tests/test_online_execution_controller.py | 6cb0918c6c046d771e7ba586e8d6c14c4c6d97c24cdbf2dff01d8c5c9ff8af16 |

Actual browser/Chromium/Sandbox, network, external submission, payment and user
media access were not performed. External entry-point guard tests and permanently
false execution/submission result properties preserve this stage's boundary.
