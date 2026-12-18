"""Standalone read-only timing diagnostic; never makes a network probe.

Each selected stage owns a fresh PowerShell process. Query workers separately
measure their prerequisite module import and query. Only our Popen handle is
killed on timeout; no process-name/tree/service termination is performed.
"""
import argparse
from datetime import datetime, timezone
import ctypes
import json
import math
import os
from pathlib import Path
import stat
import subprocess
import time
from uuid import uuid4


STAGES = ('powershell_startup','netadapter_import','get_netadapter','nettcpip_import','get_netroute')
WORKER_TIMEOUT = 15
CLEANUP_TIMEOUT = 3
CAPTURE_LIMIT = 65536
PREFIX = 'SUNNY_SNAPSHOT_DIAG '


def _local(path, *, binary=False):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts or str(path).startswith(('\\\\','//')):
        raise ValueError('SNAPSHOT_DIAG_LOCAL_PATH_REQUIRED')
    if os.name == 'nt' and ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) != 3:
        raise ValueError('SNAPSHOT_DIAG_FIXED_DRIVE_REQUIRED')
    for part in (*reversed(path.parents),path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            break
        if (stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0) & 0x400
                or (not binary and stat.S_ISREG(info.st_mode) and info.st_nlink != 1)):
            raise ValueError('SNAPSHOT_DIAG_PATH_REDIRECTION_REJECTED')
    if path.resolve() != path:
        raise ValueError('SNAPSHOT_DIAG_PATH_ALIAS_REJECTED')
    return path


def _shell():
    path = _local(Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe',binary=True)
    if not path.is_file():
        raise ValueError('SNAPSHOT_DIAG_POWERSHELL_MISSING')
    return path


def _script(stage):
    if stage not in STAGES:
        raise ValueError('SNAPSHOT_DIAG_STAGE_INVALID')
    bootstrap = r'''
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
[Console]::OutputEncoding=New-Object System.Text.UTF8Encoding($false)
function Emit([hashtable]$value) {
    $value['pid']=[int]$PID
    $value['at_utc']=[DateTime]::UtcNow.ToString('o')
    [Console]::Out.WriteLine('SUNNY_SNAPSHOT_DIAG '+($value | ConvertTo-Json -Depth 6 -Compress))
    [Console]::Out.Flush()
}
$phase='process_startup'
$timer=$null
try {
    $p=[Diagnostics.Process]::GetCurrentProcess()
    $started=$p.StartTime.ToUniversalTime()
    $ready=[DateTime]::UtcNow
    Emit @{event='boot';process_start_utc=$started.ToString('o');boot_ready_utc=$ready.ToString('o');startup_ms=($ready-$started).TotalMilliseconds}
'''
    body = ''
    if stage != 'powershell_startup':
        module = 'NetAdapter' if stage in ('netadapter_import','get_netadapter') else 'NetTCPIP'
        body += ("\n$phase='module_import'\nEmit @{event='begin';phase=$phase}\n"
            "$timer=[Diagnostics.Stopwatch]::StartNew()\n"
            "$modulePath=[IO.Path]::Combine($env:SystemRoot,'System32\\WindowsPowerShell\\v1.0\\Modules\\"
            +module+"\\"+module+".psd1')\n"
            "Import-Module -Name $modulePath -ErrorAction Stop\n"
            "$timer.Stop()\nEmit @{event='end';phase=$phase;elapsed_ms=$timer.Elapsed.TotalMilliseconds}\n")
        if stage.startswith('get_'):
            query = ("Get-NetAdapter -IncludeHidden | ForEach-Object { "
                "[pscustomobject]@{if_index=[int]$_.ifIndex;status=[string]$_.Status} }"
                if stage == 'get_netadapter' else
                "Get-NetRoute -PolicyStore ActiveStore | Where-Object { "
                "$_.DestinationPrefix -eq '0.0.0.0/0' -or $_.DestinationPrefix -eq '::/0' } | "
                "ForEach-Object { [pscustomobject]@{if_index=[int]$_.ifIndex;destination_prefix=[string]$_.DestinationPrefix} }")
            body += ("$phase='query'\nEmit @{event='begin';phase=$phase}\n"
                "$timer=[Diagnostics.Stopwatch]::StartNew()\n$rows=@("+query+")\n"
                "$timer.Stop()\nEmit @{event='end';phase=$phase;elapsed_ms=$timer.Elapsed.TotalMilliseconds;result_count=$rows.Count;data=@($rows)}\n")
    ending = r'''
    $phase='process_exit'
    Emit @{event='complete'}
    exit 0
} catch {
    $record=$_
    if ($null -ne $timer) { $timer.Stop() }
    Emit @{event='error';phase=$phase;exception_type=$record.Exception.GetType().FullName;message=$record.Exception.Message;fully_qualified_error_id=$record.FullyQualifiedErrorId;script_stack=$record.ScriptStackTrace}
    [Console]::Error.WriteLine($record.ToString())
    [Console]::Error.Flush()
    exit 1
}
'''
    return bootstrap+body+ending


def _exception(error):
    if isinstance(error,subprocess.TimeoutExpired):
        return dict(type='TimeoutExpired',timeout_seconds=error.timeout)
    return dict(type=type(error).__name__,message=str(error)[:2048],
                errno=getattr(error,'errno',None),winerror=getattr(error,'winerror',None))


def _capture(path):
    try:
        with _local(path).open('rb') as stream:
            raw = stream.read(CAPTURE_LIMIT+1)
        return raw[:CAPTURE_LIMIT].decode('utf-8',errors='replace'),len(raw)>CAPTURE_LIMIT,None
    except Exception as error:
        return None,False,_exception(error)


def _cleanup(process):
    result = dict(kill_requested=False,confirmed_exited=False,exit_code=None,error=None,
                  cleanup_wait_error=None,timeout_seconds=CLEANUP_TIMEOUT)
    try:
        if process.poll() is None:
            result['kill_requested'] = True
            try:
                process.kill()  # Owned process HANDLE only. Never WMI/service/name/tree kill.
            except Exception as error:
                result['error'] = _exception(error)
        code = process.wait(timeout=CLEANUP_TIMEOUT)
        result.update(confirmed_exited=True,exit_code=code)
    except Exception as error:
        result['cleanup_wait_error'] = _exception(error)
    return result


def _protocol(row):
    events, invalid = [], row['stdout_truncated'] or row['stdout_read_error'] is not None
    for line in (row['stdout'] or '').splitlines():
        if not line.startswith(PREFIX):
            continue
        try:
            value = json.loads(line[len(PREFIX):])
            if type(value) is not dict or type(value.get('pid')) is not int or value['pid'] != row['pid']:
                raise ValueError('pid mismatch')
            events.append(value)
        except (ValueError,TypeError):
            invalid = True
    row['events'] = events
    row['last_observed_phase'] = 'process_startup'
    ends, boot, signature = {},None,[]
    for value in events:
        event,phase = value.get('event'),value.get('phase')
        if event == 'boot':
            boot = value
            signature.append('boot')
            row['last_observed_phase'] = 'startup_ready'
        elif event in ('begin','end') and phase in ('module_import','query'):
            signature.append(event+':'+phase)
            row['last_observed_phase'] = phase if event == 'begin' else phase+'_completed'
            if event == 'end':
                ends[phase] = value
        elif event == 'error':
            signature.append('error')
            row['last_observed_phase'] = phase
        elif event == 'complete':
            signature.append('complete')
            row['last_observed_phase'] = 'process_exit'
        else:
            invalid = True
    def number(value):
        return type(value) in (int,float) and math.isfinite(value) and value >= 0
    if boot is not None and number(boot.get('startup_ms')):
        row['startup_ms'] = boot['startup_ms']
    else:
        invalid = True
    for phase,key in (('module_import','module_load_ms'),('query','duration_ms')):
        if phase in ends:
            if number(ends[phase].get('elapsed_ms')):
                row[key] = ends[phase]['elapsed_ms']
            else:
                invalid = True
    if row['stage'] == 'powershell_startup':
        row['duration_ms'] = row['startup_ms']
        expected = ['boot','complete']
    else:
        expected = ['boot','begin:module_import','end:module_import']
        if row['stage'].startswith('get_'):
            expected += ['begin:query','end:query']
        else:
            row['duration_ms'] = row['module_load_ms']
        expected += ['complete']
    if 'query' in ends:
        query = ends['query']
        if (type(query.get('result_count')) is int and type(query.get('data')) is list
                and query['result_count'] == len(query['data'])):
            row['result_count'],row['result'] = query['result_count'],query['data']
        else:
            invalid = True
    return not invalid and signature == expected


def _run_stage(stage, work, shell, *, popen_factory=None):
    script = _script(stage)  # Validate before writes/process creation.
    folder = _local(Path(work)/stage)
    folder.mkdir(exist_ok=False)
    out_path,err_path = folder/'stdout.log',folder/'stderr.log'
    row = dict(stage=stage,status='launch_failed',pid=None,exit_code=None,timed_out=False,
        exception=None,create_process_ms=None,worker_elapsed_ms=None,startup_ms=None,
        module_load_ms=None,duration_ms=None,result_count=None,result=None,
        stdout_file=str(out_path),stderr_file=str(err_path),
        termination=dict(kill_requested=False,confirmed_exited=False,exit_code=None,error=None))
    process = None
    start = time.monotonic()
    with out_path.open('xb') as stdout,err_path.open('xb') as stderr:
        try:
            process = (popen_factory or subprocess.Popen)([str(shell),'-NoProfile','-NonInteractive','-Command',script],
                stdin=subprocess.DEVNULL,stdout=stdout,stderr=stderr,cwd=folder,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            row.update(pid=process.pid,create_process_ms=round((time.monotonic()-start)*1000,3))
            row['exit_code'] = process.wait(timeout=WORKER_TIMEOUT)
            row['termination'].update(confirmed_exited=True,exit_code=row['exit_code'])
            row['status'] = 'completed' if row['exit_code'] == 0 else 'failed'
        except (Exception,KeyboardInterrupt) as error:
            row['exception'] = _exception(error)
            row['timed_out'] = isinstance(error,subprocess.TimeoutExpired)
            row['status'] = ('timeout' if row['timed_out'] else
                             'interrupted' if isinstance(error,KeyboardInterrupt) else
                             'failed' if process is not None else 'launch_failed')
            if process is not None:
                row['termination'] = _cleanup(process)
                row['exit_code'] = row['termination']['exit_code']
                if not row['termination']['confirmed_exited']:
                    row['status'] = 'cleanup_failed'
        finally:
            row['worker_elapsed_ms'] = round((time.monotonic()-start)*1000,3)
    # Regular files instead of PIPE: reading does not wait for descendant EOF.
    # Reopen separately, so a failed-to-stop child cannot share our file cursor.
    for stream,path in (('stdout',out_path),('stderr',err_path)):
        value,truncated,error = _capture(path)
        row[stream],row[stream+'_truncated'],row[stream+'_read_error'] = value,truncated,error
    valid = _protocol(row)
    if row['status'] == 'completed' and (not valid or row['stderr_read_error'] is not None):
        row['status'] = 'protocol_error'
    if row['status'] != 'completed':
        row['result'],row['result_count'] = None,None  # Never fabricate an empty success.
    return row


def diagnose(*, stage='all'):
    if os.name != 'nt' or os.environ.get('USERNAME') != 'WDAGUtilityAccount':
        raise ValueError('SNAPSHOT_DIAG_SANDBOX_REQUIRED')
    if stage != 'all' and stage not in STAGES:
        raise ValueError('SNAPSHOT_DIAG_STAGE_INVALID')
    shell = _shell()
    root = _local(Path(os.environ['LOCALAPPDATA'])/'SunnyAIReels'/'snapshot_diagnostics')
    root.mkdir(parents=True,exist_ok=True)
    _local(root)
    work = _local(root/uuid4().hex)
    work.mkdir(exist_ok=False)
    selected = STAGES if stage == 'all' else (stage,)
    rows,stop = [],False
    for name in selected:
        if stop:
            rows.append(dict(stage=name,status='not_run',reason='prior_cleanup_failure_or_interrupt',
                             pid=None,exit_code=None,result=None,duration_ms=None))
            continue
        row = _run_stage(name,work,shell)
        rows.append(row)
        stop = row['status'] in ('cleanup_failed','interrupted')
    ok = all(row['status'] == 'completed' for row in rows)
    report = dict(schema_version=1,ok=ok,
        code='SNAPSHOT_DIAGNOSTIC_COMPLETED' if ok else 'SNAPSHOT_DIAGNOSTIC_INCOMPLETE',
        diagnostic_only=True,security_verdict='not_evaluated',network_probe_executed=False,
        observed_at_utc=datetime.now(timezone.utc).isoformat(),
        per_worker_timeout_seconds=WORKER_TIMEOUT,cleanup_timeout_seconds=CLEANUP_TIMEOUT,
        stages=rows,evidence_file=str(work/'diagnostic.json'))
    try:
        with (work/'diagnostic.json').open('x',encoding='utf-8') as stream:
            json.dump(report,stream,ensure_ascii=True,indent=2)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception as error:
        report.update(ok=False,code='SNAPSHOT_DIAG_SAVE_FAILED',save_error=_exception(error))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description='Read-only Sandbox PowerShell/module/query timing diagnostic')
    parser.add_argument('--snapshot-diagnostics',action='store_true')
    parser.add_argument('--stage',choices=('all',*STAGES),default='all')
    args = parser.parse_args(argv)
    if not args.snapshot_diagnostics:
        print(json.dumps(dict(ok=False,code='SNAPSHOT_DIAG_OPT_IN_REQUIRED')))
        return 1
    try:
        report = diagnose(stage=args.stage)
    except Exception as error:
        print(json.dumps(dict(ok=False,code='SNAPSHOT_DIAG_SETUP_FAILED',exception=_exception(error))))
        return 1
    print(json.dumps(report,ensure_ascii=True))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
