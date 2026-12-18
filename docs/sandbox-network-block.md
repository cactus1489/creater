# Scoped Sandbox HTTP/HTTPS OS-denial diagnostic

## Single-process security snapshot timing

The before/after snapshot still uses one Windows PowerShell process per snapshot
and a 15-second process-exit wait. There is no automatic retry or timeout increase.
The fixed script explicitly imports the system NetAdapter and NetTCPIP manifests,
then performs the same adapter/default-route queries. No network setting changes.

Six ordered stages are recorded: `powershell_startup`, `netadapter_import`,
`get_netadapter`, `nettcpip_import`, `get_netroute`, `json_output`.
PowerShell emits flushed `SUNNY_SECURITY_SNAPSHOT` JSON events to stderr with PID,
UTC begin/end times and Stopwatch elapsed milliseconds. Startup elapsed time is
process StartTime to bootstrap readiness; its end event is emitted after readiness.
The final stage includes result JSON serialization and stdout write/flush, but not
its own timing-event serialization or process shutdown. Event output has overhead.

Only the completed result JSON is written to stdout. The parent requires zero exit,
complete ordered timing events with the owned PID, untruncated streams and valid
result schema. Partial JSON, missing events, nonzero exit or timeout fail closed,
even if the query finished or full JSON was already written.

`security_before_diagnostics` and `security_after_diagnostics` contain timings,
events, bounded partial stdout/stderr, truncation flags, last observed/completed
stage, exit code and termination evidence. `security_before_error` and
`security_after_error` hold safe Python error summaries. These fields are separate
from the snapshots and MUST NOT participate in `security_unchanged`. The network
diagnostic retains its existing `{ok:false,code:SECURITY_SNAPSHOT_FAILED}` failure
snapshot; the recovery diagnostic retains `null` for a failed collection.

Capture uses two ordinary temporary files (not PIPE), closed/removed after each
collection. At most 65,536 bytes per stream are included in evidence; this is a
read/evidence bound, not a disk quota. Raw PowerShell errors can include local
module paths and stack text: treat diagnostic evidence as local troubleshooting
data. No arbitrary Python exception message, environment or user data is logged.

On timeout/interruption the parent terminates only its own PowerShell handle and
waits at most three additional seconds for cleanup. It records failure to confirm
exit; it never terminates a process tree, WMI/CIM provider or service. Missing end
events retain null completion/duration rather than invented successful timings.
The parent records total elapsed time and separate process-creation duration;
these overlap child timings and must not be summed. Process creation and cleanup
are outside the 15-second exit-wait budget. This does not promise a 15-second
wall-clock bound for the entire snapshot.

Host tests use injected workers; one test kills/reaps a local sleeping Python
child, and another parses the fixed PowerShell script without running its queries.
Actual Sandbox collection and its timing overhead require separate user approval.
Do not run this network-probe CLI merely to inspect snapshot timing: it attempts
the external requests documented below if preflight succeeds.

This standalone TEST explicitly attempts HEAD requests to only:

- `http://1.1.1.1/` over IPv4 TCP port 80
- `https://1.1.1.1/` over IPv4 TCP port 443

It never starts Playwright/Chromium, imports project policy/stores, changes
Sandbox/network settings, uses Chrome profiles/cookies/login credentials, follows
redirects, sends a body, or reads/downloads a response body. Only fixed protocol
headers and a constant diagnostic User-Agent are sent if the OS allows connection.
The socket connects directly to the numeric IP: no DNS or environmental proxy.
TLS certificate verification stays enabled; no client certificate is used.

## What a pass means

For BOTH independent targets, the diagnostic must observe all of:

1. The HTTP request API was invoked and the real IPv4 `socket.connect()` call
   was attempted for the exact approved address/port.
2. That connect call raised an `OSError` reporting Winsock 10013 (access denied),
   10050 (network down), 10051 (network unreachable), or 10065 (host unreachable).
3. TCP did not connect; no TLS handshake or HTTP header send completed.
4. Socket cleanup succeeded, and before/after reference config and queried
   adapter/default-route state are unchanged and meet safety preconditions.

Adapter inactivity or absence of a default route is NEVER sufficient evidence.
It only permits the bounded test to begin. Socket creation/setup failure is not
a TCP attempt. Timeout, DNS error, connection refusal (10061), unknown errors,
missing observations and other unsupported codes are inconclusive, not passes.

Any TCP connection success makes that target `network_reachable` for this test,
even if HTTP returns 403/500, response parsing fails, the request later times out,
or TLS certificate/handshake verification fails. Both targets are tested
independently, even when one is reachable; user cancellation stops further probes.
If observation is interrupted, unknown attempt fields are `null`, not fabricated
`false`. A partial/inconclusive/cancelled test never succeeds.

These are OS-REPORTED denials/unreachability for two target ports. They do NOT
prove the `.wsb` setting is the sole cause, that no packet ever left, that the
reference file was used to launch this VM, or that all external networking is
blocked. No IPv6, UDP, DNS, WebSocket, other IP or other port is probed. No packet
capture claim is made. An error from an endpoint/router is not relabeled as
exclusive proof of a Sandbox policy.

## Preserved security settings

Before AND after requests, read (never set) `Get-NetAdapter -IncludeHidden` and
active-store default routes via `Get-NetRoute`. MAC addresses, gateway addresses,
credentials and environment dumps are not logged. Unknown query state fails
closed. An active adapter/default route refuses the test before any request.

The adjacent `chromium-offline-project.wsb` is the default REFERENCE file; an
explicit `--wsb-file` can select another local reference. Its XML must declare
exactly one `Networking=Disable` and only read-only mappings. Raw file SHA-256,
non-sensitive configured security fields and query results are recorded before
and after. Other settings such as the existing enabled clipboard are preserved.
The script has no setter, install step, elevation step or Sandbox launch step.

Reference-file equality is not attestation of active VM policy. The JSON says
`wsb_reference_is_running_vm_attestation=false`. Adapter/route snapshots are only
point-in-time supporting observations. Settings changes/query failure fail the
overall diagnostic, even if both TCP denials were observed.

## Explicit manual execution INSIDE the existing offline Sandbox

Do not run this on the host or enable networking. No browser launch is needed.
Python isolation disables project/site startup imports and Python environment
overrides; this script uses only the already installed standard library:

```powershell
& 'C:\Python312\python.exe' -I -S -B 'C:\SunnyAIReels\config\check_sandbox_network_block.py' --network-block-test --approve-external-probe
$LASTEXITCODE
```

The two flags authorize ONLY this fixed two-target test. There are no target,
port, arbitrary URL, credential or proxy options. Without opt-in/approval or
outside the expected Sandbox account, it refuses before any query/probe/write.
Account name is an accident-prevention guard, not a VM isolation guarantee.

Each socket operation has a 3-second timeout; local security queries have a
15-second timeout. Only response status/headers are parsed, never a body. There
are no request retries. Evidence is saved atomically in a new guest-local folder:

`%LOCALAPPDATA%\SunnyAIReels\network_checks\<unique-id>\evidence.json`

No existing result, approval, run ledger, source file or `.wsb` is overwritten.
The final stdout JSON matches the saved evidence. Saving evidence failure makes
the command fail and retains observations in stdout; never treat a failed save
as a successful completed diagnostic. Sandbox-local evidence disappears when
the Sandbox is closed unless the user separately preserves it.

## Expected result shape (NOT an actual Sandbox observation)

A successful run has:

- `ok=true`, `code=TARGET_PORTS_OS_BLOCK_OBSERVED`, exit code 0
- two `probes`, HTTP port 80 and HTTPS port 443, both with
  `request_api_invoked=true`, `tcp_connect_attempted=true`,
  `tcp_connected=false`, `http_request_sent=false`, `os_block_observed=true`
- each error includes actual exception type, raw `errno`/`winerror`, phase
  `tcp_connect`, and OS-code-derived message; arbitrary exception text is omitted
- `security_unchanged=true`, equal before/after WSB hashes
- `proves_all_external_network_blocked=false`

Do not expect a particular error number in advance. Preserve the ACTUAL codes
and evidence file. Unsupported errors return `NETWORK_INCONCLUSIVE`, reachable
TCP returns `NETWORK_REACHABLE`, and security problems return
`SECURITY_PREFLIGHT_FAILED` or `SECURITY_CHANGED`, with nonzero exit code.

The old Runtime `external_requests_attempted=false` is unchanged and is NOT used
as evidence here. Local DOM/PNG/Artifact checks remain a different command.

## Host verification

```powershell
& '.venv\Scripts\python.exe' -B -m unittest discover -s tests -p test_sandbox_network_block.py -v
& '.venv\Scripts\python.exe' -B -m unittest discover -s tests -q
```

Host tests prohibit real sockets/DNS and inject socket/query results. They verify
classification, independent protocol records, actual call boundaries, TLS/HTTP
reachability failures, proxy avoidance, unchanged policy, partial observations,
and evidence saving. Simulated Winsock errors are NOT real Sandbox evidence.
Actual Sandbox observations must be supplied by the operator separately.
