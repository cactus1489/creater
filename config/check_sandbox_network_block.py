"""Explicit Sandbox-only, two-target OS network diagnostic; stdlib only.

No browser, proxy, DNS lookup, redirect, cookies, client credentials or body.
Adapter/route absence is ONLY a safety precondition, never blocking evidence.
Only an actual numeric IPv4 socket.connect failure can prove a scoped OS denial.
"""
import argparse
import ctypes
from datetime import datetime, timezone
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import socket
import ssl
import stat
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from uuid import uuid4


TARGET_IP = '1.1.1.1'
PORTS = {'http':80, 'https':443}
TIMEOUT = 3.0
WSA_CONNECT_DENIALS = frozenset((10013,10050,10051,10065))
SNAPSHOT_STAGES = ('powershell_startup','netadapter_import','get_netadapter',
                   'nettcpip_import','get_netroute','json_output')
SNAPSHOT_PREFIX = 'SUNNY_SECURITY_SNAPSHOT '
SNAPSHOT_TIMEOUT = 15
SNAPSHOT_CLEANUP_TIMEOUT = 3
SNAPSHOT_CAPTURE_LIMIT = 65536


class ProbeConfigError(ValueError):
    pass


def _require(condition, code):
    if not condition:
        raise ProbeConfigError(code)


def _local(path, *, system_binary=False):
    path = Path(path)
    _require(path.is_absolute() and '..' not in path.parts
             and not str(path).startswith(('\\\\','//')), 'LOCAL_PATH_REQUIRED')
    if os.name == 'nt':
        _require(ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) == 3, 'FIXED_LOCAL_DRIVE_REQUIRED')
    for part in (*reversed(path.parents),path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            break
        _require(not stat.S_ISLNK(info.st_mode)
            and not getattr(info,'st_file_attributes',0) & 0x400
            and (system_binary or not stat.S_ISREG(info.st_mode) or info.st_nlink == 1),
            'PATH_REDIRECTION_REJECTED')
    _require(path.resolve() == path, 'PATH_ALIAS_REJECTED')
    return path


def _read_wsb(path):
    path = _local(path)
    with path.open('rb') as stream:
        raw = stream.read(65537)
    _require(len(raw) <= 65536, 'WSB_TOO_LARGE')
    text = raw.decode('utf-8-sig')
    _require('<!DOCTYPE' not in text.upper() and '<!ENTITY' not in text.upper(), 'WSB_DTD_REJECTED')
    root = ET.fromstring(text)
    _require(root.tag == 'Configuration' and len(root.findall('Networking')) == 1
        and root.findtext('Networking','').strip() == 'Disable', 'WSB_NETWORKING_NOT_DISABLED')
    mappings = root.findall('./MappedFolders/MappedFolder')
    readonly = bool(mappings) and all(len(row.findall('ReadOnly')) == 1
        and row.findtext('ReadOnly','').strip().lower() == 'true' for row in mappings)
    _require(readonly, 'WSB_READONLY_REQUIRED')
    settings = {name:root.findtext(name) for name in ('Networking','ClipboardRedirection',
        'AudioInput','VideoInput','PrinterRedirection','vGPU','MemoryInMB')}
    return dict(sha256=hashlib.sha256(raw).hexdigest(),settings=dict(
        networking='Disable',all_mappings_read_only=True,mapped_folder_count=len(mappings),
        configured_security=settings,logon_command_present=root.find('LogonCommand') is not None))


def _snapshot_script():
    # stderr carries flushed timing events; stdout contains ONLY the final JSON.
    script = r'''
$ErrorActionPreference='Stop'
$ProgressPreference='SilentlyContinue'
[Console]::OutputEncoding=New-Object System.Text.UTF8Encoding($false)
function Emit([hashtable]$value) {
    $value['pid']=[int]$PID
    if (-not $value.ContainsKey('at_utc')) { $value['at_utc']=[DateTime]::UtcNow.ToString('o') }
    [Console]::Error.WriteLine('SUNNY_SECURITY_SNAPSHOT '+($value | ConvertTo-Json -Depth 5 -Compress))
    [Console]::Error.Flush()
}
$phase='powershell_startup'
$timer=$null
try {
    $started=[Diagnostics.Process]::GetCurrentProcess().StartTime.ToUniversalTime()
    $ready=[DateTime]::UtcNow
    Emit @{event='begin';stage=$phase;at_utc=$started.ToString('o')}
    Emit @{event='end';stage=$phase;elapsed_ms=($ready-$started).TotalMilliseconds}
'''
    steps = (
        ('netadapter_import', "$modulePath=[IO.Path]::Combine($env:SystemRoot,'System32\\WindowsPowerShell\\v1.0\\Modules\\NetAdapter\\NetAdapter.psd1'); Import-Module -Name $modulePath -ErrorAction Stop | Out-Null"),
        ('get_netadapter', "$a=@(Get-NetAdapter -IncludeHidden | ForEach-Object { [pscustomobject]@{if_index=[int]$_.ifIndex;status=[string]$_.Status} })"),
        ('nettcpip_import', "$modulePath=[IO.Path]::Combine($env:SystemRoot,'System32\\WindowsPowerShell\\v1.0\\Modules\\NetTCPIP\\NetTCPIP.psd1'); Import-Module -Name $modulePath -ErrorAction Stop | Out-Null"),
        ('get_netroute', "$r=@(Get-NetRoute -PolicyStore ActiveStore | Where-Object { $_.DestinationPrefix -eq '0.0.0.0/0' -or $_.DestinationPrefix -eq '::/0' } | ForEach-Object { [pscustomobject]@{if_index=[int]$_.ifIndex;destination_prefix=[string]$_.DestinationPrefix} })"),
        ('json_output', "$json=[pscustomobject]@{adapters=$a;default_routes=$r} | ConvertTo-Json -Depth 4 -Compress; [Console]::Out.Write($json); [Console]::Out.Flush()"))
    for phase, command in steps:
        script += ("\n$phase='"+phase+"'\nEmit @{event='begin';stage=$phase}\n"
            "$timer=[Diagnostics.Stopwatch]::StartNew()\n"+command+"\n"
            "$timer.Stop()\nEmit @{event='end';stage=$phase;elapsed_ms=$timer.Elapsed.TotalMilliseconds}\n")
    return script+r'''
    exit 0
} catch {
    $record=$_
    $elapsed=$null
    if ($null -ne $timer) { $timer.Stop(); $elapsed=$timer.Elapsed.TotalMilliseconds }
    Emit @{event='error';stage=$phase;elapsed_ms=$elapsed;exception_type=$record.Exception.GetType().FullName;message=$record.Exception.Message;fully_qualified_error_id=$record.FullyQualifiedErrorId;script_stack=$record.ScriptStackTrace}
    exit 1
}
'''


def _snapshot_error(error):
    # Arbitrary Python exception messages may contain sensitive paths/data.
    value = dict(type=type(error).__name__,code=str(error) if type(error) is ProbeConfigError
                 else 'SECURITY_SNAPSHOT_FAILED',errno=getattr(error,'errno',None),
                 winerror=getattr(error,'winerror',None))
    if isinstance(error,subprocess.TimeoutExpired): value['timeout_seconds'] = error.timeout
    return value


def _snapshot_events(details):
    signature, valid = [], True
    by_name = {row['name']:row for row in details['stages']}
    for line in details['stderr'].splitlines():
        if not line.startswith(SNAPSHOT_PREFIX): continue
        try:
            event = json.loads(line[len(SNAPSHOT_PREFIX):])
            _require(type(event) is dict and type(event.get('pid')) is int
                and event['pid'] == details['pid'], 'SECURITY_TIMING_INVALID')
            stage, kind = event['stage'],event['event']
            _require(stage in by_name and kind in ('begin','end','error'), 'SECURITY_TIMING_INVALID')
            stamp = datetime.fromisoformat(event['at_utc'].replace('Z','+00:00'))
            _require(stamp.utcoffset() is not None and stamp.utcoffset().total_seconds()==0,
                     'SECURITY_TIMING_INVALID')
            row = by_name[stage]
            details['events'].append(event)
            signature.append((stage,kind))
            details['last_observed_stage'] = stage
            if kind == 'begin': row.update(status='started',started_at_utc=event['at_utc'])
            else:
                elapsed = event.get('elapsed_ms')
                _require(type(elapsed) in (float,int) and math.isfinite(elapsed) and elapsed>=0,
                         'SECURITY_TIMING_INVALID')
                row.update(status='completed' if kind=='end' else 'failed',elapsed_ms=elapsed,
                           completed_at_utc=event['at_utc'] if kind=='end' else None)
                if kind == 'end': details['last_completed_stage'] = stage
        except (ValueError,TypeError,KeyError,AttributeError): valid = False
    return valid and signature == [(stage,event) for stage in SNAPSHOT_STAGES for event in ('begin','end')]


def _security_snapshot(wsb_file, *, diagnostics=None):
    details = diagnostics if diagnostics is not None else {}
    details.clear()
    details.update(ok=False,pid=None,exit_code=None,timed_out=False,timeout_seconds=SNAPSHOT_TIMEOUT,
        started_at_utc=datetime.now(timezone.utc).isoformat(),completed_at_utc=None,
        last_completed_stage=None,last_observed_stage='powershell_startup',events=[],
        stages=[dict(name=name,status='not_started',started_at_utc=None,completed_at_utc=None,
                     elapsed_ms=None) for name in SNAPSHOT_STAGES],
        termination=dict(kill_requested=False,confirmed_exited=False,exit_code=None,error=None),
        stdout='',stderr='',stdout_truncated=False,stderr_truncated=False,error=None)
    started = time.monotonic()
    process = None
    try:
        wsb = _read_wsb(wsb_file)
        shell = _local(Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe',
                       system_binary=True)
        command = [str(shell),'-NoProfile','-NonInteractive','-Command',_snapshot_script()]
        # Regular temporary files preserve partial output without waiting for a
        # descendant to close inherited PIPE handles. Both are removed on close.
        with tempfile.TemporaryFile() as stdout,tempfile.TemporaryFile() as stderr:
            try:
                launch = time.monotonic()
                details['process_launch_at_utc'] = datetime.now(timezone.utc).isoformat()
                process = subprocess.Popen(command,stdin=subprocess.DEVNULL,stdout=stdout,stderr=stderr,
                    creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                details.update(pid=process.pid,create_process_ms=(time.monotonic()-launch)*1000)
                details['stages'][0].update(status='started',started_at_utc=details['process_launch_at_utc'])
                details['exit_code'] = process.wait(timeout=SNAPSHOT_TIMEOUT)
                details['termination'].update(confirmed_exited=True,exit_code=details['exit_code'])
            except BaseException as error:
                details['timed_out'] = isinstance(error,subprocess.TimeoutExpired)
                if process is not None:
                    try:
                        if process.poll() is None:
                            details['termination']['kill_requested'] = True
                            process.kill()  # Only the process HANDLE we created.
                        code = process.wait(timeout=SNAPSHOT_CLEANUP_TIMEOUT)
                        details['termination'].update(confirmed_exited=True,exit_code=code)
                        details['exit_code'] = code
                    except Exception as cleanup_error:
                        details['termination']['error'] = _snapshot_error(cleanup_error)
                raise
            finally:
                for name,stream in (('stdout',stdout),('stderr',stderr)):
                    stream.seek(0)
                    raw = stream.read(SNAPSHOT_CAPTURE_LIMIT+1)
                    details[name] = raw[:SNAPSHOT_CAPTURE_LIMIT].decode('utf-8-sig',errors='replace')
                    details[name+'_truncated'] = len(raw)>SNAPSHOT_CAPTURE_LIMIT
                    if name=='stdout': output = raw
                details['protocol_complete'] = _snapshot_events(details)
                if details['timed_out']:
                    for row in details['stages']:
                        if row['status']=='started': row['status']='timeout'
        _require(details['exit_code']==0 and details['termination']['confirmed_exited']
            and not details['stdout_truncated'] and not details['stderr_truncated'], 'SECURITY_QUERY_FAILED')
        _require(details['protocol_complete'], 'SECURITY_TIMING_INVALID')
        value = json.loads(output.decode('utf-8-sig'))
        _require(type(value) is dict and set(value) == {'adapters','default_routes'}
            and type(value['adapters']) is list and type(value['default_routes']) is list, 'SECURITY_QUERY_INVALID')
        for item in value['adapters']:
            _require(type(item) is dict and set(item) == {'if_index','status'}
                and type(item['if_index']) is int and item['if_index'] > 0
                and type(item['status']) is str, 'SECURITY_QUERY_INVALID')
        for item in value['default_routes']:
            _require(type(item) is dict and set(item) == {'if_index','destination_prefix'}
                and type(item['if_index']) is int and item['if_index'] > 0
                and item['destination_prefix'] in ('0.0.0.0/0','::/0'), 'SECURITY_QUERY_INVALID')
        details['ok'] = True
        return dict(ok=True,wsb_sha256=wsb['sha256'],wsb=wsb['settings'],
            adapters=sorted(value['adapters'],key=lambda x:(x['if_index'],x['status'])),
            default_routes=sorted(value['default_routes'],key=lambda x:(x['if_index'],x['destination_prefix'])))
    except BaseException as error:
        details['error'] = _snapshot_error(error)
        raise
    finally:
        details['completed_at_utc'] = datetime.now(timezone.utc).isoformat()
        details['worker_elapsed_ms'] = (time.monotonic()-started)*1000


def _safe_snapshot(wsb_file, *, diagnostics=None):
    try:
        return _security_snapshot(wsb_file,diagnostics=diagnostics)
    except Exception as error:
        if diagnostics is not None: diagnostics['error'] = _snapshot_error(error)
        return dict(ok=False,code='SECURITY_SNAPSHOT_FAILED')


def _eligible(snapshot):
    inactive = {'disabled','disconnected','not present','notpresent','down'}
    return (snapshot.get('ok') is True and snapshot['wsb'].get('networking') == 'Disable'
        and snapshot['wsb'].get('all_mappings_read_only') is True
        and not snapshot['default_routes']
        and all(item['status'].lower() in inactive for item in snapshot['adapters']))


def _not_run(protocol, reason):
    _require(protocol in PORTS, 'PROTOCOL_NOT_ALLOWED')
    return dict(protocol=protocol,target=f'{protocol}://{TARGET_IP}/',target_ip=TARGET_IP,
        port=PORTS[protocol],method='HEAD',request_api_invoked=False,tcp_connect_attempted=False,
        tcp_connected=False,tls_handshake_attempted=False,tls_established=False,
        http_request_sent=False,http_status=None,phase='not_started',error=None,
        cleanup_error=None,elapsed_ms=0.0,os_block_observed=False,outcome=reason)


def _error(error, phase):
    # Never log arbitrary exception text, remote content, environment or paths.
    errno = getattr(error,'errno',None)
    winerror = getattr(error,'winerror',None)
    errno = errno if type(errno) is int else None
    winerror = winerror if type(winerror) is int else None
    message = None
    try:
        if os.name == 'nt' and winerror is not None:
            message = ctypes.FormatError(winerror).strip()
        elif errno is not None:
            message = os.strerror(errno)
    except (OSError,ValueError,OverflowError):
        pass
    return dict(type=type(error).__name__,errno=errno,winerror=winerror,phase=phase,os_message=message,
        is_os_error=isinstance(error,OSError) and not isinstance(error,(TimeoutError,socket.gaierror,ssl.SSLError)))


def _blocked_evidence(row):
    error = row.get('error') or {}
    code = error.get('winerror')
    if code is None:
        code = error.get('errno')
    return (row.get('request_api_invoked') is True and row.get('tcp_connect_attempted') is True
        and row.get('tcp_connected') is False and row.get('cleanup_error') is None
        and row.get('http_request_sent') is False and row.get('http_status') is None
        and row.get('tls_handshake_attempted') is False and error.get('is_os_error') is True
        and error.get('phase') == 'tcp_connect' and code in WSA_CONNECT_DENIALS
        and error.get('type') not in ('TimeoutError','gaierror','SSLError','SSLCertVerificationError'))


def _tls_context():
    # Unlike create_default_context, do not honor SSLKEYLOGFILE from environment.
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    return context


class _Connection(http.client.HTTPConnection):
    def __init__(self, protocol, row, socket_factory, context_factory):
        super().__init__(TARGET_IP,PORTS[protocol],timeout=TIMEOUT)
        self.protocol,self.row = protocol,row
        self.socket_factory,self.context_factory = socket_factory,context_factory

    def connect(self):
        self.row['phase'] = 'socket_create'
        self.sock = self.socket_factory(socket.AF_INET,socket.SOCK_STREAM,socket.IPPROTO_TCP)
        self.sock.settimeout(TIMEOUT)
        self.row['phase'] = 'tcp_connect'
        self.row['tcp_connect_attempted'] = True
        self.sock.connect((TARGET_IP,self.port))  # Numeric IPv4: no getaddrinfo/DNS/proxy.
        self.row['tcp_connected'] = True
        if self.protocol == 'https':
            self.row['phase'] = 'tls_handshake'
            self.row['tls_handshake_attempted'] = True
            self.sock = self.context_factory().wrap_socket(self.sock,server_hostname=TARGET_IP)
            self.row['tls_established'] = True

    def send(self, data):
        if self.sock is None:
            self.connect()
        self.row['phase'] = 'http_send'
        super().send(data)
        self.row['http_request_sent'] = True


def _probe(protocol, *, socket_factory=None, context_factory=None):
    row = _not_run(protocol,'not_dispatched')
    connection = _Connection(protocol,row,socket_factory or socket.socket,context_factory or _tls_context)
    start = time.monotonic()
    try:
        row['request_api_invoked'] = True
        connection.request('HEAD','/',headers={'User-Agent':'SunnyAIReels-Sandbox-Network-Probe/1'})
        row['phase'] = 'http_response'
        response = connection.getresponse()
        row['http_status'] = response.status
        response.close()  # HEAD only; never read/download a body or follow a redirect.
    except Exception as error:
        row['error'] = _error(error,row['phase'])
    finally:
        try:
            connection.close()
        except Exception as error:
            row['cleanup_error'] = _error(error,'socket_close')
        row['elapsed_ms'] = round((time.monotonic()-start)*1000,3)
    row['os_block_observed'] = _blocked_evidence(row)
    if row['tcp_connected']:
        row['outcome'] = 'network_reachable'
    elif row['os_block_observed']:
        row['outcome'] = 'os_connect_blocked'
    else:
        row['outcome'] = 'inconclusive' if row['tcp_connect_attempted'] else 'probe_error'
    return row


def _write_report(report):
    root = _local(Path(os.environ['LOCALAPPDATA'])/'SunnyAIReels'/'network_checks')
    root.mkdir(parents=True,exist_ok=True)
    _local(root)
    work = _local(root/uuid4().hex)
    work.mkdir(exist_ok=False)
    path = _local(work/'evidence.json')
    report['evidence_file'] = str(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=work,suffix='.tmp',delete=False) as stream:
            temporary = Path(stream.name)
            raw = json.dumps(report,ensure_ascii=True,sort_keys=True,indent=2).encode('utf-8')
            _require(stream.write(raw) == len(raw), 'EVIDENCE_SHORT_WRITE')
            stream.flush()
            os.fsync(stream.fileno())
        _local(path)
        os.replace(temporary,path)  # Destination is in an exclusively new directory.
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def run_check(*, approved=False, wsb_file=None):
    _require(approved is True,'EXTERNAL_PROBE_APPROVAL_REQUIRED')
    _require(os.name == 'nt' and os.environ.get('USERNAME') == 'WDAGUtilityAccount','SANDBOX_REQUIRED')
    wsb_file = Path(wsb_file) if wsb_file is not None else Path(__file__).with_name('chromium-offline-project.wsb')
    before_diagnostics,after_diagnostics = {},{}
    before = _safe_snapshot(wsb_file,diagnostics=before_diagnostics)
    probes = []
    interrupted = False
    try:
        for protocol in PORTS:
            if interrupted:
                probes.append(_not_run(protocol,'not_run_interrupted'))
            elif not _eligible(before):
                probes.append(_not_run(protocol,'not_run_security_preflight'))
            else:
                try:
                    probes.append(_probe(protocol))
                except KeyboardInterrupt:
                    interrupted = True
                    incomplete = _not_run(protocol,'interrupted_observation_incomplete')
                    for field in ('request_api_invoked','tcp_connect_attempted','tcp_connected',
                                  'tls_handshake_attempted','tls_established','http_request_sent','elapsed_ms'):
                        incomplete[field] = None  # The observation was lost; do not invent "not attempted".
                    probes.append(incomplete)
    finally:
        after = _safe_snapshot(wsb_file,diagnostics=after_diagnostics)
    unchanged = before.get('ok') is True and after.get('ok') is True and before == after
    observed = len(probes) == 2 and all(_blocked_evidence(row)
        and row.get('protocol') == protocol and row.get('target_ip') == TARGET_IP
        and row.get('port') == PORTS[protocol] and row.get('method') == 'HEAD'
        and row.get('target') == f'{protocol}://{TARGET_IP}/'
        for protocol,row in zip(PORTS,probes))
    if not _eligible(before):
        code = 'SECURITY_PREFLIGHT_FAILED'
    elif not unchanged or not _eligible(after):
        code = 'SECURITY_CHANGED'
    elif interrupted:
        code = 'PROBE_INTERRUPTED'
    elif any(row['tcp_connected'] for row in probes):
        code = 'NETWORK_REACHABLE'
    elif observed:
        code = 'TARGET_PORTS_OS_BLOCK_OBSERVED'
    else:
        code = 'NETWORK_INCONCLUSIVE'
    report = dict(schema_version=1,ok=code == 'TARGET_PORTS_OS_BLOCK_OBSERVED',code=code,
        observed_at_utc=datetime.now(timezone.utc).isoformat(),
        scope=dict(ipv4=TARGET_IP,tcp_ports=[80,443],protocols=['http','https'],method='HEAD'),
        security_before=before,security_after=after,security_unchanged=unchanged,
        security_before_diagnostics=before_diagnostics,security_after_diagnostics=after_diagnostics,
        security_before_error=before_diagnostics.get('error'),security_after_error=after_diagnostics.get('error'),
        targets_os_block_observed=observed,proves_all_external_network_blocked=False,
        wsb_reference_is_running_vm_attestation=False,probes=probes)
    try:
        _write_report(report)
    except Exception:
        report.update(ok=False,measurement_code=report['code'],code='EVIDENCE_SAVE_FAILED',evidence_file=None)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description='Sandbox-only fixed HTTP/HTTPS OS connection-denial diagnostic')
    parser.add_argument('--network-block-test',action='store_true')
    parser.add_argument('--approve-external-probe',action='store_true')
    parser.add_argument('--wsb-file',type=Path)
    args = parser.parse_args(argv)
    if not args.network_block_test:
        print(json.dumps(dict(ok=False,code='NETWORK_BLOCK_TEST_OPT_IN_REQUIRED')))
        return 1
    try:
        report = run_check(approved=args.approve_external_probe,wsb_file=args.wsb_file)
    except ProbeConfigError as error:
        print(json.dumps(dict(ok=False,code=str(error))))
        return 1
    except Exception:
        print(json.dumps(dict(ok=False,code='NETWORK_BLOCK_TEST_SETUP_FAILED')))
        return 1
    print(json.dumps(report,ensure_ascii=True))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
