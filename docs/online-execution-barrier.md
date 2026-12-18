# Online execution barrier

## 2026-12-15 writer boundary audit and limits

Sandbox findings `raw_sql_writer` and `legacy_json_writer_emulation` are genuine
limits of a cooperative lock. They are NOT proof that a public Store writer skipped
the barrier. The diagnostic deliberately uses a separate sqlite3 connection and
os.replace under the SAME filesystem principal, without Store constructors/APIs.
Its original probes and exposure verdicts remain unchanged. This hardening does
not make those two raw probes pass or certify production readiness.

| Path / caller | Target | Existing ownership boundary | Hardening |
| --- | --- | --- | --- |
| Approval save/revoke -> transaction -> _write | approvals.json | guarded_writer -> Store lock -> require_writer | reject removal/change of previously committed history before replace |
| Run register/transition -> transaction -> _write | online_runs.json | barrier -> Job lock where required -> Store lock -> require_writer | reject stale history or removal of another job |
| Ledger constructor/create, reserve/mark_submitted/mark_uncertain/release/settle -> _write | cost_ledger.json | store_guard/guarded_writer -> Store lock -> require_writer | reject shorter/rewritten events or config changes before publication |
| Coordinator coordinate/recover/coordinate_execution/mark_execution_pending/mark_execution_consumed/review_execution/settle_local -> _save | online_cost_coordination.json | _call/_lock -> domain checks -> submission lock -> require_writer | same append-only check; settlement/recovery meanings unchanged |
| Execution initialize/register/consume_attempt -> _connection(write=True) | executions.sqlite3 and rollback journal | public writer guard -> BEGIN IMMEDIATE -> CAS/UNIQUE/events | require writer BEFORE opening DB/BEGIN; validate fixed Store path |
| Execution get/history/verify_integrity and low-level read handles | same DB | schema/history verification | mode=ro, query_only=ON, authorizer denies DML/DDL/ATTACH and mutable PRAGMAs |
| Execution journal recovery during read | synthetic/owned existing DB | previously implicit SQLite recovery could write | recovery uses a separately barrier-owned rw transaction, then reopens ro; errors/busy fail closed |
| Execution _append_event | execution_events | previously only caller convention | instance helper now requires matching Store path and barrier ownership |
| Controller execute/recover | all five stores through public APIs | outer common barrier | no Controller edits, no raw DB/file publishing added |
| Generic state_store.atomic_json / JSONLedger | Fake/Pipeline JSON paths | jobs path / file lock, NOT Online barrier | refuse reserved Online filenames and bound Online store subtrees before publication; JSONLedger refuses these at construction |
| Diagnostic raw_worker, fault-worker DB backup, idempotency copy setup | exclusively fresh synthetic diagnostic trees | intentionally raw test code | unchanged, never operating state |

Actual defects reproduced before fixing: a Store read connection committed a SQL
UPDATE; a barrier-owning caller could publish an old valid document through each
of the four low-level JSON publishers; generic atomic_json could target Online
state inside jobs. Existing normal public callers do not use these bypasses, but
the low-level/reusable operating APIs were callable. Old-compatible Coordinator
JSON reading remains supported; its execution-scope checks are not relaxed.

Append-only comparison uses canonical JSON so dataclass tuples and JSON-loaded
lists compare by stored representation. It preserves schemas and all committed
history, and runs BEFORE temporary publication, not after corruption is committed.
Authorization still comes from the barrier: valid JSON/hashes alone grant none.
This adds a read/verification per JSON publish and may increase latency.

Generic reserved names are case-insensitive: all five Store filenames, the domain
manifest/lock and SQLite journal. Unbound/missing-domain paths do not make these
names writable by the generic API. Ordinary fake_backend.json, flow_state.json,
browser_receipts.json and Pipeline outputs retain their existing APIs. Configured
Online store subtrees also reject other filenames through the generic API.

### Not solved by this patch

- Another sqlite3.connect or os.replace/write_bytes under a principal with write
  access can still alter files. SQLite read authorizers apply to OUR connections
  only. Same-interpreter arbitrary Python is not an isolation boundary either.
- SHA-256 chains and SQLite integrity_check are integrity/consistency checks,
  not identity, consent, anti-rollback anchors or write authorization. Replacing
  a syntactically valid store_id can still leave verify_integrity().ok true.
- Replacing the entire JSON history directly bypasses the new pre-publication
  check. A self-consistent rollback of all files is not prevented by local hashes.
- Old binaries/running processes do not acquire new guards by changing source
  files. No old binary was executed in this audit.
- No SID/ACL owner separation or read-only-client/write-only-service architecture
  is implemented. Preventing raw same-account writes needs a separately protected
  writer identity/service and OS-enforced access control (including directories,
  DB journals, temp files and the domain manifest). Do not assume ACLs against
  another account stop a process running as the authorized writer account.

Tests target isolated temporary fixtures. They retain an explicit test that a
separate same-account SQLite connection CAN change metadata while the barrier is
held, so this limitation cannot silently become a claimed security guarantee.
Do not remove/weaken raw Sandbox exposure probes. Full Sandbox diagnostics were
not rerun; future validation must distinguish the new API guards from the raw OS
boundary, and record exposures, denied checks and unavailable privileges honestly.
All real external submissions remain blocked; no approval/cost policy, WSB,
network or browser behavior is enabled by this work.

### Host verification for this audit

- New writer-boundary suite: 12 passed, zero skipped/failures/errors. This includes
  the explicit successful same-account raw SQLite counterexample, not a claim that
  all raw attacks were blocked.
- Existing focused stores: Approval 10 passed; Run 23 passed/1 skipped; Ledger
  30 passed/1 skipped; ExecutionStore 24 passed/2 skipped.
- Full regression: 1,036 total, 1,016 passed, 20 skipped, zero failures/errors,
  exit code 0, 1,896.527 seconds. No existing tests were changed.
- Commands: `.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p test_online_writer_boundaries.py`
  and `.\.venv\Scripts\python.exe -B -m unittest discover -s tests` (full run with
  `PYTHONDONTWRITEBYTECODE=1`). Existing focused suites were also run individually.
- No real browser, network, submission/payment, user media or full Sandbox
  security diagnostic was executed. Test mutations targeted temporary fixtures.
- Before/after SHA-256: seven operating source files and this document changed,
  one new test file; all other baseline files (including config/WSB/diagnostics,
  Controller, approval/policy models and existing tests) stayed unchanged.

Strict integration: all five Online Store writer families require a valid domain
at their own entry points. Missing or mismatched bindings fail closed, including
initialization writes. There is no unmanaged local-write compatibility mode and
no skip-barrier option. The original Runner remains prepare_only; all real
generation/submission blocks remain in place.

## Explicit domain setup

Supply an existing trusted local root containing five existing, non-overlapping
store directories. The domain manifest and native lock live in the root, outside
all store directories, particularly outside the SQLite-only directory.

```python
from pathlib import Path
from app.flow.online_execution_barrier import OnlineExecutionBarrier, writer_guard

root = Path(r'C:\trusted-state\online')
stores = {role: root / role for role in
          ('approval', 'ledger', 'run', 'coordinator', 'execution')}
# The caller first prepares the directories; initialize does not create them.
barrier = OnlineExecutionBarrier.initialize(root, stores=stores, purpose='local_diagnostic')

with barrier.hold():
    with writer_guard(stores['approval'], 'approval'):
        pass  # Real public Store writers acquire this same guard themselves.
```

initialize creates only .online-execution.lock and .online-execution-domain.json.
Files are created exclusively; an existing manifest must exactly match configured
directories. It is never overwritten/rebound. Partial bootstrap is a failure to
investigate, not permission to reset. No user DB, JSON state or revisions change.
The manifest has schema_version=1, a stable domain_id, immutable purpose,
exact role/path bindings,
and an unkeyed SHA-256 checksum. The checksum is not an authentication signature.

writer_guard(directory, role) discovers the ancestor manifest on every call and
requires an exact role/directory binding. Missing, overlapping, corrupt, incompatible
or inaccessible bindings fail closed. It never auto-initializes an unbound store.
No skip-barrier option is provided. Reopening a barrier/store cannot select a
different lock while using the same validated domain directory.

Purpose is explicitly test, local_diagnostic, or production. Test fixtures create
isolated purpose=test domains; unit tests never disable the barrier or permit
unbound writes. require_production() rejects test/diagnostic domains and does not
authorize generation even for a production domain. Existing manifests cannot be
upgraded/rebound by initialize. Production bootstrap beneath a non-production
ancestor is rejected. This is a code/ACL trust boundary, not protection against a
privileged actor rewriting all files.

Nested diagnostic domains are permitted only in a branch not owned by any parent
domain's Store directory. A nested binding cannot shadow an ancestor Store path.
Cross-domain lock nesting is still forbidden. The local Runtime diagnostics create
fresh purpose=local_diagnostic domains in their NEW working directories only;
existing user data is never auto-bound, reset or migrated. Earlier manifests that
lack purpose are incompatible and fail closed rather than being rewritten.

## Locking

Each process has a registry keyed by PID and normalized domain root, shared by all
barrier instances. A nonblocking threading.RLock excludes other threads. The same
thread can reenter without relocking the native byte, so a workflow can call
guarded Store writers while it owns the outer barrier. Other processes
use Windows msvcrt nonblocking byte-range locking (POSIX flock fallback).

The lock is opened r+b, never created during hold. The opened handle is checked
against the current regular, single-link, one-byte lock file. Access errors are
not classified as contention merely because they are PermissionError. Normal
lock contention produces BarrierBusy; other failures produce safe BarrierError
codes. No automatic retries, indefinite waits, lease expiry or forced unlocking.
OS handle closure on process termination releases native ownership.

Required integration order:

1. Common barrier.
2. Coordinator submission lock, if used.
3. One Store's own lock or SQLite transaction.

RunStore retains Job Lock -> Store Lock inside step 3. Existing file locks remain
non-reentrant. inner_lock_scope() marks inner ownership so requesting the outer
barrier afterward fails with ONLINE_BARRIER_LOCK_ORDER. Same-thread reentry while
already holding the same outer barrier is allowed. Cross-domain nesting fails
rather than introducing A/B lock-order cycles.

Body exceptions retain their identity/type: the barrier does not turn a Store's
validation, revision or permission failure into barrier contention. Native unlock
and handle close are attempted on exit; a cleanup error without a prior exception
is reported safely. Same-thread callbacks and reentry are synchronous contracts;
do not treat thread-local ownership as async-task-local ownership.

## Writer integration

Every listed public path now participates without requiring an outer Controller:

| Store | Required guarded paths |
| --- | --- |
| ApprovalStore | save, revoke |
| CostLedger | reserve, mark_submitted, mark_uncertain, release, settle, initialization writes |
| RunStore | register and transition, before Job Lock |
| Coordinator | constructor creation and every persistent checkpoint, before submission lock |
| ExecutionStore | initialize (including file creation), register and consume_attempt before SQLite writes |

Approval/Run/Ledger public writers use guarded_writer decorators. Ledger's
constructor enters store_guard before its initialization transaction. Coordinator
_lock enters the barrier before submission.lock, verifies all injected stores
belong to that same domain, and covers creation, coordinate, recover, review and
settle_local. Its submit() remains permanently blocked and makes no state changes.
ExecutionStore also guards every write connection for future write methods.
Low-level JSON _write/_save functions require pre-existing barrier ownership;
they refuse late lock acquisition. Store path/directory consistency is checked so
a mutable directory cannot select one domain while writing another Store path.

Store-local safe error families are preserved: native barrier contention maps to
StoreBusy, LedgerBusy or ExecutionStoreBusy as appropriate. Binding/order/access
failures remain ordinary Store errors, not retryable busy. Coordinator's existing
safe blocked/recovery result contract remains in place.

Run job locks, JSON transactions and SQLite transaction bodies mark inner ownership.
Calling a writer while holding job_lock without the outer barrier is now an order
error. Callers that intentionally hold a Job Lock first must acquire the common
barrier BEFORE it. Existing synthetic callback/race tests were arranged in that
order without relaxing approval/cleanup/revision expectations. Session leases are
separate lifetime ownership locks and are not repurposed as writer barriers.

No Controller, Coordinator semantic extension, SQLite schema extension, model
state change or actual submission was implemented. SQLite CAS/UNIQUE and JSON
atomic publication remain unchanged.

## Trust boundary and limitations

Explicit absolute fixed-local-drive paths only on Windows. UNC, relative paths,
dot-dot, ADS, symlinks/reparse points and hardlinked manifest/lock files are denied.
Ancestors and all configured store directories are validated. Untrusted creation,
rename, link replacement and DB/JSON writes must also be prevented with Windows
ACLs; path checks cannot close every lstat/open replacement race. This module does
not configure ACLs, authenticate human consent or prevent valid old backups/VM
clones from rolling back state. Older binaries and direct raw-file writers do not
cooperate: stop/exclude them before relying on any future managed Online domain.

A barrier serializes cooperating writers in one domain; it is neither a multi-file transaction
nor proof of remote exactly-once submission. Readers return individual snapshots
unless the caller holds the barrier for the entire multi-store observation.
Revocation cannot recall an already dispatched request. No network, browser,
AI service, real cost action or Sandbox setting change occurs here.

Fake/Offline Engine/Adapter state files and ArtifactStore publication are outside
this Online Store barrier. Runtime artifact receipt locks are also a separate
existing subsystem; this step does not turn registration into execution control.
No unsupported global guarantee over arbitrary file writes or other domains is
made. Public readers may create native lock files/recover SQLite journals under
their existing local storage mechanisms; semantic writer entry points are the
guarded API set above. No async-task ownership or cross-machine lock is claimed.

## Verification

```powershell
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -p test_online_execution_barrier.py -q
```

The barrier suite includes actual public writer participation, cross-Store
thread/process contention, same-thread Store/Coordinator reentry, missing/wrong
bindings, access failures, initializer refusal without data creation, private
write ownership, path retargeting, cross-domain dependency rejection, purpose and
nested-domain separation, and terminated child lock release. File permission
failures are injected; native process locks are real. Host results are recorded
after final regression. Sandbox execution, real ACL changes, power loss and
adversarial pathname replacement are not tested.

## Changed files in strict integration

Core changes add locking/ownership checks only. Record formats, revision edges,
cost semantics, CAS/UNIQUE rules and submission blocks are retained. Diagnostic
changes only prepare purpose-bound state in NEW work directories. Tests explicitly
bootstrap isolated domains and arrange callbacks in outer-barrier-before-inner-lock
order; their approval, revision, cleanup and integrity expectations remain intact.

- app/flow/cost_ledger.py
- app/flow/online_approval_store.py
- app/flow/online_cost_coordinator.py
- app/flow/online_execution_barrier.py
- app/flow/online_execution_store.py
- app/flow/online_run_store.py
- app/flow/playwright_runtime_check.py
- app/flow/playwright_runtime_failures.py
- tests/test_cost_ledger.py
- tests/test_online_approval_store.py
- tests/test_online_browser_port.py
- tests/test_online_browser_port_concurrency.py
- tests/test_online_cost_coordinator.py
- tests/test_online_execution_barrier.py
- tests/test_online_execution_store.py
- tests/test_online_preflight.py
- tests/test_online_runner.py
- tests/test_online_runner_store.py
- tests/test_online_runtime_integration.py
- tests/test_online_run_store.py
- docs/online-execution-barrier.md
- config/check_runtime_artifact_idempotency.py

No new files were needed in this continuation. Existing job data and Sandbox
configuration were not mutated or initialized. Previously unbound Stores refuse
writes until the owner explicitly configures a valid domain. Missing/incompatible
domain metadata is never automatically repaired, overwritten or replaced.

## Final Host verification (2026-12-11)

- Barrier suite: 28 passed, 0 skipped, 0 failures/errors; exit 0.
- Full regression: 927 total, 907 passed, 20 skipped, 0 failures/errors;
  exit 0, 1184.945 seconds. Existing skipped environment/integration tests are
  not represented as successful execution. No real Chromium or service ran.
- Earlier focused regressions: ApprovalStore 10/10; CostLedger 30 passed/1 skipped;
  RunStore 23 passed/1 skipped; Coordinator 33/33; Runner/RunStore 26/26;
  BrowserPort 33/33; BrowserPort concurrency 28/28; injected Runtime integration
  15/15; Runtime artifact idempotency 9/9; ExecutionStore 24 passed/2 skipped.
- A preliminary full run was deliberately stopped to add initialization overlap
  protection. Its interrupted result is not counted as a test failure or pass;
  the complete final run above includes that protection.
- Public writer audit: Approval 2, Ledger 5 and constructor writes, Run 2,
  Execution 3 plus write-connection guard, Coordinator all persistent paths.
  All direct public writer paths use the same role-bound barrier; low-level
  JSON writers require existing ownership. No supported unguarded writer path
  was found. Direct raw-file/SQLite access and obsolete binaries are outside
  the cooperative protocol and require OS access control.
- SHA-256 baseline: 152 existing app/tests/config/docs files; 22 intentionally
  modified, 130 unchanged, 0 added, 0 deleted. Fake/Offline/Engine/BrowserSession,
  OnlineRunner, approval/policy models, ExecutionContract and .wsb files unchanged.
- No operational JSON/DB data was reset or migrated. Unit stores/domains are
  isolated temporary fixtures; diagnostic initialization targets new work only.
- No network, browser, Flow/Runway, real generation/payment, personal material
  access/upload, Sandbox execution or Sandbox configuration change performed.
- Not verified: actual Sandbox with this revision, real ACL-denial setup,
  hostile path races, async tasks, cross-machine locking or physical power loss.
  Multi-store read/check/act still needs an outer barrier in a later Controller;
  this stage neither creates that Controller nor claims cross-store transactions.

SHA-256 before/after for changed code and tests (this report excludes its own
after hash to avoid a recursive self-hash):

| File | Before | After |
| --- | --- | --- |
| app/flow/cost_ledger.py | `5a1fe391ce079e7cfbba638e0d657b1804c69bdfece4c1f9a8f365bc63a0ae3e` | `1ff0d4d30c52b2e87e823b63bdf36bcfa36dcf24fb0d90550ae43292bfcdc877` |
| app/flow/online_approval_store.py | `cf119495d8b8179a7033bcf08c858efd683325a439aca30933568189a072dd04` | `572754976ceebf55054ec5e817ae5c4b57b610fd9d74b698ef66e43c7fb3fcf8` |
| app/flow/online_cost_coordinator.py | `72c7d1bdd16393ca93434cf94c92e62a3e454bf4852027f0587e6300870a9193` | `2409ba8d32de6cd8b1d6f412c3e2e2283b3ca0e5b851014740c71ef9b40c67d3` |
| app/flow/online_execution_barrier.py | `1b990300032106e8faafb1ecf591e2c1c886af16624da60063f880b2c2933f8c` | `154ee583d8365374045035dba53f81b2bd369b03e7975a78b588034be7699f7c` |
| app/flow/online_execution_store.py | `6767272c80fb20cc773bbf3ad53ca1a660da96ea89bc4df3bbf1bf6bd00b8488` | `cd56b09ece3e8c5ab0caae31e769eb051d1ac267cb2f6db8fccd37a2c9f7757a` |
| app/flow/online_run_store.py | `5b441b9eadba6a5bb0f0dfea3c81da22488690238f43731a93748eb265ac2256` | `f29d894f1d40a90c26bbeb2ad702561588290507fa984fb1db93d1f7fb268fc9` |
| app/flow/playwright_runtime_check.py | `9c06e1a3e2c2efd6437d85ec330c6852ae4a054a8862c64aa52a459e9fef579a` | `3e41dac48bfc41745128da91556807d0eb9ceedcae99ba950d0925d24f6f6220` |
| app/flow/playwright_runtime_failures.py | `479c7a473d959622806d79ca5d324c4f7855cfdbcfdfeec8f0d25b7a0be7b22d` | `7915cd70624cba5e92a9edd5cbcdc3645e337b136b1f8d89ec32134653306746` |
| tests/test_cost_ledger.py | `ec25d5d304af861cac6b47104834747790271dd4e237d56ce4db16dced84d900` | `b15c2b7511662b3521decdef226fbf9977f80968f6e3158d9babe11b90d3293b` |
| tests/test_online_approval_store.py | `72fb5c69ee55c13f7192671f42de03499d213520c4e3533a764ab995f873b216` | `e438c25c07db5c17dfb45f5f0969eb91542eef2ad74b4c325f4965548a4a1fc3` |
| tests/test_online_browser_port.py | `53effe57804f57b22f1e269ba57b6675211145eae1007bcd70efdb4fa3e8314f` | `89a918c9e9764ccd90bd23e8d867d70410ce9bc63368003c45a0972c89abc36f` |
| tests/test_online_browser_port_concurrency.py | `9165134ba97c70cfbc9dc55047b3b010e1606bcb37e13c1c39a45b685d9adde4` | `ac710cc440fa6fffe9cde61cc51c63783e0c6c14a6a2f2a3867493867ce2d601` |
| tests/test_online_cost_coordinator.py | `beb6663fea5b8270b606ccf3d365b8c0bae88e6d23c0dc5c1d16a8f410f2eef0` | `7f08c7e6e4971dac06ca133af062251f8ac472a6db3c10d21ba2471c47262402` |
| tests/test_online_execution_barrier.py | `dabde956ba1c0461e22db4fcdf577a8e21d3cb129c9633645966b27167d88533` | `da7b76e2a0a1a210d2f747c9711db3e52b9b7d0c82e6c021750f4d079b9f32cb` |
| tests/test_online_execution_store.py | `0f13d0e7b06a15efb7432b20c01ee1211bdbd204f8f6a3bb144adfbeb18bc5ec` | `5f3d420391022fe79fcb2f3e0ce83cb80a22ed83a91d529a01453ec85805de50` |
| tests/test_online_preflight.py | `734e596d67955e61b026e7ba15a088fd379a97731b5504cca7171f3ee1da11ab` | `367a3e120c50559fa067e70c8195e6db73461d0b7cf7a039e721f4cb592f605d` |
| tests/test_online_runner.py | `4db5ab4de574ed9c8a180b79fca6c0276f03c2fe0642e8955a374e4ead88aa8d` | `2098b5d538947d14e2a0566f1909e664e674102caa25f931a220e89af2c26647` |
| tests/test_online_runner_store.py | `f8f1e86eb66211be8aa33f1a060e6bab71802734fcc27e0fd42f0c26afc72763` | `d18c7e7cebf11fad8bd37aa1366056be7af7987dc50e08ede1a9f9f9c22a9468` |
| tests/test_online_runtime_integration.py | `d2ebbe1604c56034e2ae00f4c5c77b7414c349885724ed522e47b9017662e99d` | `5036babfc8474738a86a754613f8208016221df5f9b9d4c71ec2652c5afa8723` |
| tests/test_online_run_store.py | `9ca674f3156cbddb55e912062a0f13db460457b21ae38d3d1170d1c0a3acfb1d` | `575bdd571705c5e57b5e0c940e92b6d73f611b8ee0e2329c5000c054942ecd0c` |
| config/check_runtime_artifact_idempotency.py | `78336d3929abc8974a33cc19e427e99f9ca9d5730d464e909264dce8079147a4` | `e7535cb86fb2295e4fc7e2ba11b995fe04133b88cded091885d94cac399b021b` |
