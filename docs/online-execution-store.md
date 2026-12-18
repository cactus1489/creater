# Online execution SQLite store

This is local durable contract bookkeeping only. It is not connected to the
Runner, BrowserPort, Coordinator, JSON RunStore, CostLedger or external services.
All StoreResult and IntegrityResult objects expose executed=false and
submission_allowed=false. A successful consumption commit is NOT permission to
submit, a receipt for a remote request, or evidence of authentic human consent.

## API and lifecycle

```python
from pathlib import Path
from app.flow.online_execution_store import OnlineExecutionStore

# An existing, dedicated, trusted writable local directory, not a shared code root.
store = OnlineExecutionStore(Path(r'C:\trusted-local-state\execution-contracts'))
store.initialize()  # Explicit first-time bootstrap; never implicitly called.
result = store.register(new_local_contract)
restored = store.get(new_local_contract.binding.logical_job_id)
events = store.history(new_local_contract.binding.logical_job_id)
report = store.verify_integrity()

# Explicit single-use bookkeeping request; not external submission.
result = store.consume_attempt(
    new_local_contract.binding.logical_job_id,
    expected_revision=3,
    scope=new_local_contract.binding,
    submission_attempt_id=new_local_contract.binding.submission_attempt_id,
)
```

register accepts an explicitly constructed new local unconsumed contract in
prepared, reserved, or submission_intent, together with its complete model-valid
history. It does not reserve costs or prove those external observations. Exact
duplicate registration is unchanged (changed=false); conflicting identities or
history fail. A consumed or JSON-imported recovery-required contract is rejected.
Registration is not an API to replace the current row or advance an existing plan.
This first version has no general transition/update API: prepare/reserve/intent
history must be explicitly assembled before registration if consumption is wanted.

get returns the existing model's recovery_required=true snapshot. history returns
immutable model events. Calling the model's ordinary recover() on an unconsumed
snapshot still requires manual review. Neither reading, reopening a store nor
initialize automatically resumes or consumes an attempt.

Only consume_attempt internally reconstructs a non-recovery candidate, after it
has verified the CURRENT schema, snapshot, complete events, consumption record and
scope under BEGIN IMMEDIATE. This private reconstruction accepts no caller recovery
flag. It does not change or weaken OnlineExecutionContract.from_json().

## Schema and transaction boundaries

The dedicated directory contains executions.sqlite3 and, when necessary, its
SQLite rollback journal executions.sqlite3-journal. Other entries are refused.
No WAL or SHM file is allowed. DB initialization uses exclusive file creation;
existing DBs are verified, never truncated. Interrupted initialization may leave
an unusable DB: investigate it rather than silently replacing it with an empty DB.

Four tables:

| Table | Purpose and constraints |
| --- | --- |
| store_metadata | Single schema-v1 namespace and store UUID |
| executions | Primary logical job ID; unique Online job ID and attempt ID; immutable binding JSON; canonical money TEXT; current revision/state/tri-state consumed flag and snapshot |
| execution_events | Primary (logical job, revision); model event JSON and SHA-256 chain |
| attempt_consumptions | Primary logical job; unique Online job and attempt; consumed revision; binding and event hashes; foreign keys to execution/event |

The store checks the exact expected schema, including indexes/constraints (no
extra caller-defined SQL objects), PRAGMA integrity_check, foreign_key_check,
all model histories, duplicated columns, and consumption evidence on every open
transaction. Hashes detect inconsistent data, not malicious complete rewriting.

Writes use BEGIN IMMEDIATE, Rollback Journal DELETE, synchronous=EXTRA (3),
foreign_keys=ON and trusted_schema=OFF. Extension loading is disabled on each
connection. Read transactions use BEGIN to keep a consistent snapshot. Connection
timeout is bounded at 0.2 seconds; no automatic retry or network work occurs.
Amounts remain canonical Decimal strings, not SQL REAL. The contract validates
precision/currency and reservation/max-cost equality at cost gates.

Consumption transaction:

1. Acquire the SQLite write transaction and verify the complete store.
2. Load current contract; check exact expected revision, immutable binding, attempt
   ID, submission_intent state and consumed=false.
3. Calculate and validate the model successor.
4. Conditional UPDATE with the old revision, state, binding, attempt and false flag;
   require exactly one affected row.
5. INSERT the unique consumption record; INSERT the new event with its chain hash.
6. Reload and cross-check snapshot/events/consumption inside the transaction.
7. COMMIT. Only after commit return changed=true, executed=false,
   submission_allowed=false.

No INSERT OR REPLACE, record deletion, consumption reset or automatic retry API
exists. Consuming an already consumed job is a conflict, even with a new attempt
ID or current revision. Four independent spawned processes consuming the same
revision must produce exactly one successful bookkeeping change. Losers receive
conflict or bounded busy, never a fresh submission grant.

## Failures and recovery

ExecutionStoreBusy denotes actual SQLITE_BUSY/SQLITE_LOCKED. ExecutionStoreConflict
denotes unique/CAS/binding/state/consumption conflicts. Other I/O, permission,
corruption, missing-record and schema failures are ExecutionStoreError with safe
codes, never raw filesystem paths or SQLite exception messages.

Before COMMIT, failure rolls back the snapshot, event and consumption together.
An ambiguous COMMIT failure returns no success: reopen and inspect the same DB.
If it committed, the attempt stays consumed and cannot be consumed again. If it
did not commit, no submission took place in this module. Never infer authorization
to submit from either result. Rollback is attempted on failure and close is always
attempted, including rollback failure. Resource errors are not mislabeled busy.

Existing missing, corrupt, unreadable or incompatible DBs fail closed and are not
recreated. Do not manually delete a hot rollback journal. Copying only a live DB
file is not a supported backup protocol. A deliberately restored old backup can
look internally valid; hashes and a UUID inside that same DB cannot establish
freshness. VM clones and independently initialized directories do not share unique
constraints. A future external monotonic authority/single-executor policy is needed
to exclude those rollback/cloning threats.

Model approval_revision and ledger_revision stay independent. This store does not
query or atomically coordinate the JSON ApprovalStore, CostLedger or OnlineRunStore.
cost_reservation_id is an explicit opaque binding; no reservation-ID-to-ledger-job
mapping is guessed. Latest revocation, approval expiry, current ledger state and
RunStore revisions must be verified by a later authorized integration. A consumer-
only lock cannot make independent writers atomic; all relevant writers would need
a shared authority boundary or a common transactional database. Existing generation
blocks remain in place.

## Path and OS security boundary

Only explicit existing absolute dedicated directories are accepted. Relative/UNC,
dot-dot, Windows ADS and non-fixed Windows drives are refused. Ancestors and all
directory entries are checked using lstat for symlinks/reparse points (including
junctions); DB/journal must be regular files with exactly one hard link. Caller
SQL, filenames and SQLite URIs are not accepted. The internally generated escaped
file URI uses mode=rw, never implicit create. Fixed parameterized SQL handles IDs.

These checks DO NOT eliminate path replacement between lstat and SQLite open, or
while SQLite creates/opens journals. The directory and ancestors need Windows ACLs
that prevent untrusted create/delete/rename, DB/journal writes, and traversal into
attacker-controlled directories. This module does not configure ACLs or establish
that the current user's ACL is safe. Privileged tampering and hostile rollback are
outside the integrity-hash boundary. Non-Windows network mount detection is not
claimed; the supported deployment target is Windows with a fixed local drive.

In Sandbox, place the DB in a dedicated writable LOCALAPPDATA subdirectory, never
in read-only shared app/config/Python/Chromium directories. No Sandbox settings or
network policy change is needed. Guest process restart preserves local files;
destroying/recreating Windows Sandbox normally discards them. This DB therefore
cannot be the cross-Sandbox durable authority for future real paid generation.

## Verification

```powershell
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -p test_online_execution_store.py -q
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -q
```

Tests use isolated temporary directories and real spawned processes; they do not
invoke BrowserPort, network services, browsers, reservations or settlements. Fault
injection covers post-update event failure, SQLITE_FULL, zero-row CAS, rollback
failure, commit-before-failure (lost acknowledgement), and failure before commit.
These are simulated storage faults, not physical disk-full/power-loss or
OS forced-termination durability certification. Symlink tests are skipped when
the OS cannot create test links; this Host returned errno=22, which alone does
not establish that privileges are the cause. Hardlink tests independently ran.

## Host verification results (2026-12-11)

- New tests: 26 total, 24 passed, 2 skipped, 0 failures/errors; exit 0.
  The two skipped symlink creation cases returned errno=22. Directory junction
  replacement races and adversarial ACL manipulation were not OS-tested.
- Four real spawned consumer processes: exactly one successful consumption.
  New connections/store instances retain the committed consumption; reuse fails.
- Independent Online-job-only duplicate check: rejected, execution count remains 1.
- Complete regression: 899 total, 879 passed, 20 skipped, 0 failures/errors;
  exit 0, 836.524 seconds. Existing skips are not represented as passing tests.
- Actual SQLite 3.50.4, journal_mode=delete, synchronous=3, money stored as TEXT.
- Existing 146 files under app/tests/docs/config: every SHA-256 unchanged from
  the pre-implementation baseline. Only the three authorized files were added.
  Aggregate SHA-256 of sorted compact JSON (relative Windows paths -> SHA-256),
  excluding these three new files and __pycache__: `2df6c124c96ece14e87b2e9d3ab963dc6f8d71bebfec770e7b74636e91f2aa06`.
- No real browser, Sandbox, network, Flow, remote submission, cost reservation or
  settlement was executed by the new store. Existing generation blocks unchanged.
- No real OS kill/power failure or Windows Sandbox execution was performed for
  this stage. Crash boundaries were simulated; physical durability is unverified.
