# Sandbox Runtime failure verification

Goal: exercise the existing Online approval, prepared record, Port and real local
Runtime under explicit failure injection, without enabling remote actions.

Approach: a separate opt-in diagnostic module, `app.flow.playwright_runtime_failures`.
Production Runtime/Port/Runner/Store and `.wsb` remain unchanged. Host tests inject
unit drivers only. The public diagnostic suite always retains the real Sandbox
guard and real Playwright driver. No installation or download is performed.

Implementation and verification sequence:

1. Add host tests for the six failures, lock ownership, unchanged records, and recovery.
2. Add the standalone diagnostic with both explicit CLI flags and the real Sandbox guard.
3. Run host tests and full regressions; compare existing file SHA-256 values.
4. Run inside the existing network-disabled Sandbox, then inspect `report.json`.
   This last step needs a guest execution channel or manual execution by the user;
   host unit-driver results do not count as Sandbox verification.

## Cases

| Case | Injection and expected behavior |
| --- | --- |
| launch_failure | Real Playwright tries a newly created invalid `chrome.exe`; original Chromium is untouched. |
| process_terminated | Query the unique browser for the diagnostic profile; validate its open process handle's executable and creation time before terminating it. No name-wide or process-tree kill. |
| page_exception | Real browser/page creation; patch the fixed title read to raise. This is an injected application exception. |
| screenshot_failure | Close the diagnostic page immediately before calling its real screenshot method. |
| context_close_failure | Inject a Context close exception. Session/Profile ownership must remain held until explicit cleanup retry succeeds. |
| driver_stop_failure | Close the real Context, inject a driver stop exception, then remove injection and retry cleanup. |

After each fault: acquire Job/Session/Profile locks, compare approval/run JSON bytes,
and require state `prepared`, revision 1. Start the SAME job with a fresh profile,
check fixed HTML and PNG SHA-256, close, and reacquire all locks. No state transitions
or Artifact registration are performed. A failed case aborts the suite; it never
continues to launch a browser after uncertain cleanup.

## Run only inside Windows Sandbox

Close any existing test Chromium first. Use the existing read-only mappings and
unchanged network-disabled `.wsb`. Do not run these commands on the host.

```powershell
Set-Location 'C:\SunnyAIReels'
$env:PYTHONPATH = 'C:\SunnyAIReels;C:\PythonPackages'
$env:PYTHONHOME = $null
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:SUNNY_SESSION_ROOT = Join-Path $env:LOCALAPPDATA 'SunnyAIReels'
$env:SUNNY_CHROMIUM_EXECUTABLE = 'C:\Chromium\chrome-win64\chrome.exe'
$env:TEMP = Join-Path $env:SUNNY_SESSION_ROOT 'temp'
$env:TMP = $env:TEMP
$env:TMPDIR = $env:TEMP
& 'C:\Python312\python.exe' -B -s -P -m app.flow.playwright_runtime_failures --failure-tests --approve-browser-launch
$LASTEXITCODE
```

Expected, not yet proof of execution: six `status=passed` case results, final
`status=passed`, exit code 0. `work_directory` identifies the guest-local folder
containing `report.json`. All case rows must show lock release, unchanged records,
and recovery success. Close/stop failure rows must also show ownership retained
during the injected failure. Preserve failed reports; do not delete profiles or
locks to force the test green. Re-execution allocates a new suite directory.

## Limits

- Actual guest results must be reported separately from host injected-driver tests.
- Injected close/stop exceptions do not prove recovery from an indefinitely hung OS
  close operation. Sync Runtime calls and cleanup must run on their owner thread.
- If native process identity cannot be proven, the kill test fails closed; it must
  never broaden the process selection. CIM/FILETIME precision is checked conservatively.
- Unexpected Python termination, VM reset, disk exhaustion, and orphan browser
  reconciliation remain separate tests. No automatic orphan kill is implemented.
- There is no external URL request probe or packet-capture claim; networking stays
  disabled, Context is offline, routes abort, WebSockets close, and only fixed
  `about:blank` HTML is used. Test artifacts stay guest-local and are not uploaded.

Host verification commands:

```powershell
& '.venv\Scripts\python.exe' -B -m unittest discover -s tests -p test_playwright_runtime_failures.py -v
& '.venv\Scripts\python.exe' -B -m unittest discover -s tests -q
```
