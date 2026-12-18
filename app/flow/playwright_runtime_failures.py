"""Opt-in Sandbox failure diagnostic, never imported by operational runners.

Fault patches live only here. The real guard, approval, Port and lock paths are
not bypassed. Host unit tests inject drivers into the private case helper only.
"""
import argparse
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch
from uuid import uuid4

from app.flow.online_approval import OnlineApproval
from app.flow.online_approval_store import OnlineApprovalStore
from app.flow.online_browser_port import OnlineBrowserPort
from app.flow.online_preflight import PreflightRequest
from app.flow.online_runner import OnlinePlan, run_online_prepare
from app.flow.online_run_store import OnlineRunStore
from app.flow.playwright_runtime import (LocalPlaywrightRuntime, LocalRuntimeConfig,
    LocalRuntimeError, FIXTURE_HTML, _sandbox_guard, _path)
from app.flow.state_store import StoreBusy, file_lock


CASES = ('launch_failure', 'process_terminated', 'page_exception',
         'screenshot_failure', 'context_close_failure', 'driver_stop_failure')
INVALID_EXECUTABLE = b'Intentional invalid executable for offline Sandbox diagnostic\r\n'


def _require(condition, code):
    if not condition:
        raise LocalRuntimeError('FAILURE_CHECK_' + code)


def _terminate_owned_browser(runtime):
    """Terminate one verified test browser by HANDLE, never by global name/tree.

Local CIM locates the unique profile owner. Creation time and executable are
rechecked on the open handle to reject PID reuse. No unrelated process is killed.
"""
    if os.name != 'nt' or os.environ.get('USERNAME') != 'WDAGUtilityAccount':
        raise LocalRuntimeError('LOCAL_RUNTIME_SANDBOX_REQUIRED')
    config = runtime.config
    shell = _path(Path(os.environ['SystemRoot']) /
        'System32/WindowsPowerShell/v1.0/powershell.exe', readonly_binary=True)
    # The profile is passed as child-process environment data, never shell code.
    command = ("$ErrorActionPreference='Stop'; $r=@(Get-CimInstance Win32_Process "
        "-Filter \"Name='chrome.exe'\" | Where-Object { $_.CommandLine -and "
        "$_.CommandLine.Contains($env:SUNNY_FAILURE_PROFILE) -and "
        "$_.CommandLine -notmatch '(?:^|\\s)--type=' } | ForEach-Object { "
        "[pscustomobject]@{pid=[int]$_.ProcessId; "
        "created=[string]$_.CreationDate.ToUniversalTime().ToFileTimeUtc()} }); "
        "ConvertTo-Json -InputObject @($r) -Compress")
    query = subprocess.run([str(shell), '-NoProfile', '-NonInteractive', '-Command', command],
        env={**os.environ, 'SUNNY_FAILURE_PROFILE': str(config.profile_path)},
        capture_output=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
    _require(query.returncode == 0, 'PROCESS_QUERY_FAILED')
    rows = json.loads(query.stdout.decode('utf-8-sig'))
    _require(type(rows) is list and len(rows) == 1, 'PROCESS_NOT_UNIQUE')
    row = rows[0]
    _require(type(row) is dict and type(row.get('pid')) is int and row['pid'] > 0,
             'PROCESS_ID_INVALID')
    created = int(row['created'])

    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel.GetProcessTimes.argtypes = (wintypes.HANDLE, *([ctypes.POINTER(wintypes.FILETIME)] * 4))
    kernel.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD,
        wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
    kernel.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    handle = kernel.OpenProcess(0x1000 | 0x0001 | 0x100000, False, row['pid'])
    _require(bool(handle), 'PROCESS_OPEN_FAILED')
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        _require(kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)), 'PROCESS_IDENTITY_FAILED')
        actual_created = (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        # CIM CreationDate has microsecond precision; FILETIME has 100 ns units.
        _require(actual_created // 10 == created // 10, 'PROCESS_IDENTITY_FAILED')
        image = ctypes.create_unicode_buffer(32768)
        length = wintypes.DWORD(len(image))
        _require(kernel.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(length)),
                 'PROCESS_IDENTITY_FAILED')
        _require(os.path.normcase(image.value) == os.path.normcase(str(config.executable_path)),
                 'PROCESS_IDENTITY_FAILED')
        _require(kernel.TerminateProcess(handle, 31), 'PROCESS_TERMINATION_FAILED')
        _require(kernel.WaitForSingleObject(handle, 5000) == 0, 'PROCESS_TERMINATION_TIMEOUT')
    finally:
        kernel.CloseHandle(handle)
    return row['pid']


def _snapshot(work):
    return {str(path.relative_to(work)): path.read_bytes()
            for folder in ('approvals', 'runs') for path in (work/folder).rglob('*.json')}


def _available(runs, job_id, config):
    with runs.job_lock(job_id):
        pass
    with runs.session_lock(job_id):
        pass
    with file_lock(config.lock_path, root=config.session_root):
        pass


def _held(lease):
    try:
        with lease:
            pass
    except StoreBusy:
        return True
    return False


def _close(port):
    # Explicit cleanup retry only, never repeat a browser action or submission.
    result = port.close()
    if not result.ok:
        result = port.close()
    _require(result.ok, 'CLEANUP_FAILED')


def _run_case(name, base_config, work, *, driver_factory=None, terminate=None):
    """Private diagnostic case. Public suite always uses real driver/terminator."""
    _require(name in CASES, 'UNKNOWN_CASE')
    work = _path(work)
    work.mkdir(exist_ok=True)
    for folder in ('approvals', 'runs'):
        (work/folder).mkdir(exist_ok=False)
    from app.flow.online_execution_barrier import OnlineExecutionBarrier
    domain_paths={role:work/folder for role,folder in (
        ('approval','approvals'),('run','runs'),('ledger','ledger'),
        ('coordinator','coordinator'),('execution','execution'))}
    for folder in domain_paths.values(): folder.mkdir(exist_ok=True)
    barrier=OnlineExecutionBarrier.initialize(work,stores=domain_paths,purpose='local_diagnostic')
    config = replace(base_config, session_root=work/'session', profile_name='runtime_'+uuid4().hex)
    config.temporary_path.mkdir(parents=True)
    if name == 'launch_failure':
        invalid = work/'invalid_binary'/'chrome.exe'
        invalid.parent.mkdir()
        with invalid.open('xb') as stream:
            stream.write(INVALID_EXECUTABLE)
        config = replace(config, executable_path=invalid)
    approvals, runs = OnlineApprovalStore(work/'approvals'), OnlineRunStore(work/'runs')
    job_id = 'runtime_failure_job'
    now = datetime.now(timezone.utc)
    task_key = hashlib.sha256(FIXTURE_HTML.encode()).hexdigest()
    grant = OnlineApproval('local_failure_approval', 'local_fixture', 'local_fixture', task_key,
        job_id, 1, now.isoformat(), (now+timedelta(minutes=15)).isoformat(), browser=True)
    approvals.save(grant, expected_revision=0)
    plan = OnlinePlan(grant.service, grant.project_id, task_key, job_id, ('browser',))
    request = PreflightRequest(grant.approval_id, 1, grant.service, grant.project_id,
        task_key, job_id, ('browser',))
    prepared = run_online_prepare(store=approvals, run_store=runs, job_id=job_id, plan=plan, request=request)
    _require(prepared.status == 'prepare_only', 'PREPARE_FAILED')
    before = _snapshot(work)
    def make_port(runtime):
        return OnlineBrowserPort(barrier=barrier, approval_store=approvals, run_store=runs, job_id=job_id,
            plan_id=prepared.plan_id, plan=plan, request=request, runtime_factory=lambda:runtime)
    runtime = LocalPlaywrightRuntime(config, _driver_factory=driver_factory)
    port = make_port(runtime)
    retained = False
    killed_pid = None
    environment = {name: str(config.temporary_path) for name in ('TEMP', 'TMP', 'TMPDIR')}
    with patch.dict(os.environ, environment):
        try:
            started = port.start()
            if name == 'launch_failure':
                _require(not started.ok and started.code == 'ONLINE_PORT_LOCAL_START_FAILED', 'LAUNCH_NOT_FAILED')
            else:
                _require(started.ok and started.executed, 'START_FAILED')
                if name == 'process_terminated':
                    killed_pid = (terminate or _terminate_owned_browser)(runtime)
                    failed = port.check_local_fixture()
                    _require(not failed.ok and failed.code in
                        ('ONLINE_PORT_LOCAL_PAGE_CLOSED', 'ONLINE_PORT_LOCAL_FIXTURE_FAILED'), 'KILL_NOT_OBSERVED')
                elif name == 'page_exception':
                    with patch.object(runtime._page, 'title', side_effect=RuntimeError('injected page fault')):
                        failed = port.check_local_fixture()
                    _require(not failed.ok and failed.code == 'ONLINE_PORT_LOCAL_FIXTURE_FAILED', 'PAGE_FAULT_NOT_OBSERVED')
                elif name == 'screenshot_failure':
                    original = runtime._page.screenshot
                    page = runtime._page
                    def closed_capture(**kwargs):
                        page.close()
                        return original(**kwargs)  # Real Playwright capture on a closed page.
                    with patch.object(page, 'screenshot', side_effect=closed_capture):
                        failed = port.check_local_fixture()
                    _require(not failed.ok and failed.code == 'ONLINE_PORT_LOCAL_FIXTURE_FAILED', 'CAPTURE_NOT_FAILED')
                else:
                    target, method = ((runtime._context, 'close') if name == 'context_close_failure'
                                      else (runtime._driver, 'stop'))
                    with patch.object(target, method, side_effect=RuntimeError('injected cleanup fault')):
                        failed = port.close()
                        _require(not failed.ok and failed.state == 'cleanup_failed', 'CLOSE_NOT_FAILED')
                        with runs.job_lock(job_id):
                            pass
                        retained = (_held(runs.session_lock(job_id)) and
                            _held(file_lock(config.lock_path, root=config.session_root)))
                        _require(retained, 'OWNERSHIP_LOST')
        finally:
            _close(port)
        _available(runs, job_id, config)
        _require(before == _snapshot(work), 'RECORDS_CHANGED')
        record = runs.get(job_id)
        _require(record.state == 'prepared' and record.revision == 1, 'FALSE_COMPLETION')
        # Same prepared job/approval, fresh profile, real normal path after fault.
        recovery_config = replace(config, executable_path=base_config.executable_path,
                                  profile_name='runtime_'+uuid4().hex)
        recovered_runtime = LocalPlaywrightRuntime(recovery_config, _driver_factory=driver_factory)
        recovered = make_port(recovered_runtime)
        try:
            _require(recovered.start().ok, 'RECOVERY_START_FAILED')
            evidence = recovered.check_local_fixture()
            _require(evidence.ok and evidence.local_evidence is not None, 'RECOVERY_FIXTURE_FAILED')
            capture = Path(evidence.local_evidence.screenshot_path)
            _require(hashlib.sha256(capture.read_bytes()).hexdigest() == evidence.local_evidence.sha256,
                     'RECOVERY_PNG_INVALID')
        finally:
            _close(recovered)
        _available(runs, job_id, recovery_config)
        _require(before == _snapshot(work), 'RECORDS_CHANGED')
        _require(not list(config.temporary_path.glob('*.tmp')), 'PARTIAL_FILE_LEFT')
    return dict(case=name, status='passed', job_lock_released=True, session_lock_released=True,
        profile_lock_released=True, records_unchanged=True, recovery_ok=True,
        record_state=record.state, ownership_retained_during_cleanup_failure=retained,
        profile=config.profile_name, recovery_profile=recovery_config.profile_name,
        terminated_pid=killed_pid)


def run_suite(*, approved=False):
    if approved is not True:
        raise LocalRuntimeError('LOCAL_RUNTIME_APPROVAL_REQUIRED')
    if os.name != 'nt' or os.environ.get('USERNAME') != 'WDAGUtilityAccount':
        raise LocalRuntimeError('LOCAL_RUNTIME_SANDBOX_REQUIRED')
    config = LocalRuntimeConfig(Path(os.environ['SUNNY_SESSION_ROOT']),
        Path(os.environ['SUNNY_CHROMIUM_EXECUTABLE']), 'runtime_'+uuid4().hex)
    _sandbox_guard(config)  # Before writes, real driver, or fault injection.
    work = _path(config.session_root/'runtime_failures'/config.profile_name)
    work.mkdir(parents=True, exist_ok=False)
    report = dict(status='passed', mode='real_playwright_sandbox', results=[],
        work_directory=str(work), external_service_actions_enabled=False)
    for name in CASES:
        print(json.dumps(dict(event='case_start', case=name)), flush=True)
        try:
            result = _run_case(name, config, work/name)
        except Exception as error:
            code = str(error) if type(error) is LocalRuntimeError else 'FAILURE_CHECK_UNEXPECTED_ERROR'
            if not (code.startswith('FAILURE_CHECK_') or code.startswith('LOCAL_RUNTIME_')):
                code = 'FAILURE_CHECK_UNEXPECTED_ERROR'
            report.update(status='failed', failed_case=name, code=code)
            break  # Never start another browser after an uncertain cleanup.
        report['results'].append(result)
        print(json.dumps(result), flush=True)
    with (work/'report.json').open('x', encoding='utf-8') as stream:
        json.dump(report, stream, ensure_ascii=True, indent=2)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description='Offline Sandbox-only Runtime failure checks')
    parser.add_argument('--failure-tests', action='store_true')
    parser.add_argument('--approve-browser-launch', action='store_true')
    args = parser.parse_args(argv)
    if not args.failure_tests:
        print('FAILURE_CHECK_OPT_IN_REQUIRED')
        return 1
    try:
        report = run_suite(approved=args.approve_browser_launch)
    except LocalRuntimeError as error:
        print(str(error))
        return 1
    except Exception:
        print('FAILURE_CHECK_SETUP_FAILED')
        return 1
    print(json.dumps(report, ensure_ascii=True))
    return 0 if report['status'] == 'passed' else 1


if __name__ == '__main__':
    raise SystemExit(main())
