"""Opt-in, no-network Sandbox diagnostic. All writable data is synthetic/new.

No operating-code fixes or approval bypass. Private fault hooks live ONLY here.
Raw-writer/TOCTOU exposures are findings, never reported as security passes.
"""
import argparse
from contextlib import ExitStack, closing
import ctypes
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import queue
import sqlite3
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

SPEC = importlib.util.spec_from_file_location('_security_reference',
    Path(__file__).with_name('check_sandbox_network_block.py'))
NET = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(NET)  # Import only; NEVER _probe/run_check/main.
DATA = b'{"synthetic_security_fixture":true}\n'
PHASES = ('before_store', 'during_write', 'after_commit', 'before_response')
FILES = ('approvals.json', 'cost_ledger.json', 'online_runs.json',
         'online_cost_coordination.json', 'executions.sqlite3')


class DiagnosticError(ValueError):
    pass


def require(value, code):
    if not value: raise DiagnosticError(code)


def row(name, status, **evidence):
    return dict(name=name, status=status, **evidence)


def failure(name, error):
    return row(name, 'failed', error_type=type(error).__name__,
               code=str(error) if type(error) is DiagnosticError else 'DIAGNOSTIC_ERROR',
               winerror=getattr(error, 'winerror', None), errno=getattr(error, 'errno', None),
               details=getattr(error, 'details', None))


def identity():
    require(os.name == 'nt' and os.environ.get('USERNAME') == 'WDAGUtilityAccount', 'SANDBOX_REQUIRED')


def local(path):
    path = Path(path)
    require(not any(':' in part for part in path.parts[1:]), 'LOCAL_PATH_REQUIRED')
    return NET._local(path)


def read_reference(path):
    value = NET._read_wsb(path)
    settings = value['settings']['configured_security']
    require(settings['MemoryInMB'] == '4096', 'MEMORY_SETTING_CHANGED')
    require(not value['settings']['logon_command_present'], 'AUTOSTART_UNEXPECTED')
    return dict(sha256=value['sha256'], settings=settings,
                all_read_only=value['settings']['all_mappings_read_only'])


def result_code(rows, *, unchanged):
    if not unchanged or any(r['status'] == 'failed' for r in rows): return 1
    if any(r['status'] == 'exposure_observed' for r in rows): return 2
    if not rows or any(r['status'] != 'passed' for r in rows): return 3
    return 0


def powershell(script, *, environment=None):
    shell = NET._local(Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe',
                       system_binary=True)
    run = subprocess.run([str(shell), '-NoProfile', '-NonInteractive', '-Command', script],
        capture_output=True, text=True, encoding='utf-8-sig', errors='replace', timeout=20,
        env=dict(os.environ, **(environment or {})), creationflags=subprocess.CREATE_NO_WINDOW)
    if run.returncode != 0:
        error=DiagnosticError('LOCAL_POWERSHELL_FAILED')
        try:
            details=json.loads(run.stdout)
            if type(details) is dict and details.get('diagnostic_error') is True: error.details=details
        except ValueError: pass
        raise error
    require(len(run.stdout) <= 65536, 'LOCAL_POWERSHELL_OUTPUT_TOO_LARGE')
    return json.loads(run.stdout)


ACL_SCRIPT = r'''
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$phase='acl_setup'
trap { [pscustomobject]@{diagnostic_error=$true;phase=$phase;error_type=$_.Exception.GetType().FullName;hresult=$_.Exception.HResult} | ConvertTo-Json -Compress; exit 1 }
$p=$env:SUNNY_SECURITY_ACL_PATH
$sid=[Security.Principal.WindowsIdentity]::GetCurrent().User
$d=Join-Path $p 'protected'
New-Item -ItemType Directory -Path $d -ErrorAction Stop | Out-Null
try {
  $phase='acl_apply'
  $acl=Get-Acl -LiteralPath $d
  $acl.SetAccessRuleProtection($true,$false)
  foreach($rule in @($acl.Access)) { $acl.RemoveAccessRuleSpecific($rule) }
  $rule=[Security.AccessControl.FileSystemAccessRule]::new($sid,'FullControl','ContainerInherit,ObjectInherit','None','Allow')
  $acl.AddAccessRule($rule)
  Set-Acl -LiteralPath $d -AclObject $acl
} catch { throw } # Preserve the real exception; no file probe after failed ACL.
$file=Join-Path $d 'probe.bin'
$phase='allowed_probe'
[IO.File]::WriteAllText($file,'synthetic ACL fixture')
$allowed=[IO.File]::ReadAllText($file) -eq 'synthetic ACL fixture'
$parent=Get-Acl -LiteralPath $d
$child=Get-Acl -LiteralPath $file
$inherited=@($child.Access | Where-Object {$_.IsInherited}).Count -gt 0
$rules=@($parent.Access | ForEach-Object { [pscustomobject]@{
 sid=$_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value;
 type=[string]$_.AccessControlType;rights=[string]$_.FileSystemRights;inherited=$_.IsInherited} })
$failureRoot=Join-Path $p 'does-not-exist'
$failed=$false
try { Set-Acl -LiteralPath $failureRoot -AclObject $acl; [IO.File]::WriteAllText((Join-Path $failureRoot 'must-not-exist'),'bad') }
catch { $failed=-not (Test-Path -LiteralPath (Join-Path $failureRoot 'must-not-exist')) }
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
public class AnonymousFileProbe {
 [DllImport("kernel32.dll")] static extern IntPtr GetCurrentThread();
 [DllImport("advapi32.dll",SetLastError=true)] static extern bool ImpersonateAnonymousToken(IntPtr t);
 [DllImport("advapi32.dll",SetLastError=true)] static extern bool RevertToSelf();
 [DllImport("kernel32.dll",CharSet=CharSet.Unicode,SetLastError=true)]
 static extern SafeFileHandle CreateFile(string p,uint a,uint s,IntPtr sa,uint c,uint f,IntPtr t);
 public string sid="";
 public int readError=-1,writeError=-1,impersonationError=0;
 public void Run(string path) {
  if(!ImpersonateAnonymousToken(GetCurrentThread())) { impersonationError=Marshal.GetLastWin32Error(); return; }
  try {
   sid=System.Security.Principal.WindowsIdentity.GetCurrent().User.Value;
   using(var h=CreateFile(path,0x80000000,7,IntPtr.Zero,3,128,IntPtr.Zero)) { readError=h.IsInvalid?Marshal.GetLastWin32Error():0; }
   using(var h=CreateFile(path,0x40000000,7,IntPtr.Zero,3,128,IntPtr.Zero)) { writeError=h.IsInvalid?Marshal.GetLastWin32Error():0; }
  } finally { if(!RevertToSelf()) throw new Exception("REVERT_FAILED"); }
 }
}
'@
$probe=[AnonymousFileProbe]::new()
$phase='anonymous_probe'
$probe.Run($file)
[pscustomobject]@{applied=$true;protected=$parent.AreAccessRulesProtected;inherited=$inherited;
 allowed_read=$allowed;allowed_write=$true;allowed_sid=$sid.Value;owner=$parent.Owner;rules=$rules;
 anonymous_sid=$probe.sid;anonymous_read_error=$probe.readError;anonymous_write_error=$probe.writeError;
 anonymous_unavailable=($probe.impersonationError -ne 0);impersonation_error=$probe.impersonationError;
 fail_closed_observed=$failed;failure_injection='missing_acl_target'} | ConvertTo-Json -Depth 5 -Compress
'''


def acl_check(work):
    try:
        temporary=work/'compiler_temp'; temporary.mkdir(exist_ok=True)
        value = powershell(ACL_SCRIPT, environment={'SUNNY_SECURITY_ACL_PATH':str(work),
                           'TEMP':str(temporary),'TMP':str(temporary)})
        require(type(value) is dict, 'ACL_RESULT_INVALID')
        require(all(value.get(k) is True for k in ('applied','protected','inherited','allowed_read',
                                                 'allowed_write','fail_closed_observed')), 'ACL_NOT_VERIFIED')
        if value.get('anonymous_unavailable') is True:
            return row('acl', 'not_performed', evidence=value, different_authenticated_account_tested=False)
        require(value.get('anonymous_sid') == 'S-1-5-7' and value.get('anonymous_read_error') == 5
                and value.get('anonymous_write_error') == 5, 'ANONYMOUS_ACCESS_NOT_DENIED')
        return row('acl', 'passed', evidence=value, different_authenticated_account_tested=False,
                   scope='current token versus actual anonymous impersonation token; parent ACLs also apply')
    except Exception as error: return failure('acl', error)


def fixture(root, *, create):
    """New synthetic public-API fixture; never imports Host tests/user data."""
    from dataclasses import asdict
    from app.flow.online_approval import OnlineApproval, canonical
    from app.flow.online_approval_store import OnlineApprovalStore
    from app.flow.online_runner import OnlinePlan, run_online_prepare
    from app.flow.online_preflight import PreflightRequest
    from app.flow.online_run_store import OnlineRunStore
    from app.flow.cost_ledger import CostLedger
    from app.flow.online_cost_coordinator import CostBinding, OnlineCostCoordinator
    from app.flow.online_execution_contract import ExecutionBinding
    from app.flow.online_execution_store import OnlineExecutionStore
    from app.flow.online_execution_barrier import OnlineExecutionBarrier
    from app.flow.online_execution_controller import OnlineExecutionController, ExecutionRequest, reservation_reference
    root = Path(root)
    paths = {role:root/role for role in ('approval','run','ledger','coordinator','execution')}
    if create:
        for path in paths.values(): path.mkdir(exist_ok=False)
        barrier = OnlineExecutionBarrier.initialize(root, stores=paths, purpose='local_diagnostic')
        meta = dict(schema_version=1, diagnostic='sandbox_security_recovery_v1', job_id='diag_'+uuid4().hex)
        (root/'fixture.json').write_text(json.dumps(meta), encoding='utf-8')
    else:
        meta = json.loads((root/'fixture.json').read_text(encoding='utf-8'))
        require(set(meta)=={'schema_version','diagnostic','job_id'} and meta['schema_version']==1
                and meta['diagnostic']=='sandbox_security_recovery_v1', 'FIXTURE_REQUIRED')
        barrier = OnlineExecutionBarrier(root)
    job = meta['job_id']
    approvals, runs = OnlineApprovalStore(paths['approval']), OnlineRunStore(paths['run'])
    key = hashlib.sha256(DATA).hexdigest()
    plan = OnlinePlan('local_fixture','security_diagnostic',key,job,('browser',))
    request = PreflightRequest(job,1,plan.service,plan.project_id,key,job,('browser',))
    spec = canonical(dict(schema_version=1,plan=asdict(plan),request=asdict(request),settings={'fixture':'security_only'}))
    digest = hashlib.sha256(spec.encode()).hexdigest()
    if create:
        now = datetime.now(timezone.utc)
        approvals.save(OnlineApproval(job,plan.service,plan.project_id,key,job,1,now.isoformat(),
            (now+timedelta(minutes=20)).isoformat(),schema_version=2,browser=True,
            approved_max_cost='2',approved_currency='TEST_CREDIT',generation_spec_hash=digest), expected_revision=0)
    prepared = run_online_prepare(store=approvals,plan=plan,request=request,
        run_store=runs if create else None,job_id=job if create else None)
    require(prepared.status=='prepare_only','FIXTURE_PREPARE_FAILED')
    ledger = CostLedger(paths['ledger'],currency='TEST_CREDIT',total_limit='10',create=create)
    coordinator = OnlineCostCoordinator(paths['coordinator'],run_store=runs,ledger=ledger,
                                       approval_store=approvals,create=create)
    store = OnlineExecutionStore(paths['execution'])
    if create: store.initialize()
    cost = CostBinding(job,job,prepared.plan_id,plan,request,'TEST_CREDIT','2','2')
    reference = reservation_reference(domain_id=barrier.domain_id,ledger_directory=ledger.directory,cost_binding=cost)
    binding = ExecutionBinding(job,job,prepared.plan_id,job,1,reference,digest,'attempt_'+job,
                               '2','2','TEST_CREDIT','TEST_CREDIT')
    operation = ExecutionRequest(cost,binding,spec)
    controller = OnlineExecutionController(barrier=barrier,approval_store=approvals,run_store=runs,
        ledger=ledger,coordinator=coordinator,execution_store=store)
    return SimpleNamespace(root=root,barrier=barrier,approvals=approvals,runs=runs,ledger=ledger,
        coordinator=coordinator,store=store,controller=controller,request=operation,job=job,
        plan=plan,preflight=request,plan_id=prepared.plan_id)


def recover_observation(f, phase):
    before = f.store.verify_integrity()
    expected = phase in ('after_commit','before_response')
    require(before.consumption_count == int(expected), 'UNEXPECTED_CONSUMPTION_COUNT')
    with patch.object(f.store, 'consume_attempt', side_effect=AssertionError('automatic reconsume')):
        recovery = f.controller.recover(f.request)
        repeat = f.controller.execute(f.request)
    require(not recovery.executed and not recovery.submission_allowed, 'EXTERNAL_EXECUTION_UNEXPECTED')
    require(recovery.status in (('consumed_reconciled','already_consumed') if expected
            else ('manual_review_required',)), 'RECOVERY_STATE_UNEXPECTED')
    require(repeat.status in (('already_consumed',) if expected else ('recovery_required',)), 'REPEAT_STATE_UNEXPECTED')
    after = f.store.verify_integrity()
    require(after.consumption_count == int(expected), 'DUPLICATE_CONSUMPTION')
    require(f.ledger.balance().reserved == '2', 'RESERVATION_NOT_PRESERVED')
    return row(phase, 'passed', attempt_consumed=expected, consumption_count=after.consumption_count,
        recovery_status=recovery.status, repeat_status=repeat.status,
        run_state=f.runs.get(f.job).state, coordinator_phase=f.coordinator.get(f.job).phase,
        sqlite_integrity_ok=after.ok, journal_mode=after.journal_mode, synchronous=after.synchronous)


def integration_check(work):
    from app.flow.online_browser_port import OnlineBrowserPort, SimulatedBrowserRuntime
    work.mkdir(); f=fixture(work,create=True)
    calls=[]
    def factory_runtime(): calls.append('factory'); return SimulatedBrowserRuntime()
    args=dict(barrier=f.barrier,approval_store=f.approvals,run_store=f.runs,job_id=f.job,
              plan_id=f.plan_id,plan=f.plan,request=f.preflight,runtime_factory=factory_runtime)
    port=OnlineBrowserPort(**args)
    try:
        started=port.start()
        require(started.ok and started.simulated_only and not started.executed,'SIMULATED_PORT_NOT_READY')
        require(port.close().ok,'SIMULATED_PORT_CLEANUP_FAILED')
        result=f.controller.execute(f.request)
        require(result.status=='internal_consumed' and not result.executed and not result.submission_allowed,
                'INTERNAL_CONTROLLER_FAILED')
        peer=OnlineBrowserPort(**args)
        try:
            blocked=peer.start()
            require(not blocked.ok and blocked.code=='ONLINE_PORT_RECORD_MISMATCH'
                    and len(calls)==1,'CONSUMED_RUN_REOPENED_PORT')
        finally: peer.close()
        repeat=f.controller.execute(f.request)
        require(repeat.status=='already_consumed' and f.store.verify_integrity().consumption_count==1,
                'INTERNAL_DUPLICATE_NOT_BLOCKED')
        return row('online_internal_integration','passed',runtime='SimulatedBrowserRuntime',
            port_started=True,port_blocked_after_consumption=True,controller_status=result.status,
            repeat_status=repeat.status,consumption_count=1,browser_executed=False)
    finally: port.close()


def pause(phase):
    print(json.dumps(dict(checkpoint=phase, pid=os.getpid())), flush=True)
    threading.Event().wait(60)
    raise DiagnosticError('PARENT_DID_NOT_TERMINATE_CHILD')


def fault_worker(work, phase):
    f = fixture(work, create=False)
    with ExitStack() as stack:
        if phase == 'before_store':
            stack.enter_context(patch.object(f.store,'register',side_effect=lambda *a,**k:pause(phase)))
        elif phase == 'during_write':
            original = f.store._append_event
            def append(*args):
                result = original(*args)
                if args[2].revision == 4: pause(phase)
                return result
            stack.enter_context(patch.object(f.store,'_append_event',side_effect=append))
        elif phase == 'after_commit':
            original = f.store.consume_attempt
            def consume(*args, **kwargs):
                original(*args, **kwargs); pause(phase)
            stack.enter_context(patch.object(f.store,'consume_attempt',side_effect=consume))
        else:
            original = f.controller.execute
            def execute(*args, **kwargs):
                result = original(*args, **kwargs)
                require(result.status=='internal_consumed','CHILD_EXECUTION_FAILED')
                pause(phase)
            stack.enter_context(patch.object(f.controller,'execute',side_effect=execute))
        f.controller.execute(f.request)


def child_command(work, mode):
    return [sys.executable,'-B','-s','-P',str(Path(__file__).resolve()),'--child',mode,'--work',str(work)]


def crash_check(work, phase, seed):
    work.mkdir()
    f = fixture(work, create=True)
    # SQLite backup from a CLOSED synthetic seed only; never an operating DB.
    with closing(sqlite3.connect(seed.as_uri()+'?mode=ro',uri=True)) as source, \
         closing(sqlite3.connect(f.store.path)) as target:
        with target: source.backup(target)
    process = subprocess.Popen(child_command(work,phase),stdout=subprocess.PIPE,stderr=subprocess.PIPE,
        text=True,encoding='utf-8',creationflags=subprocess.CREATE_NO_WINDOW)
    messages = queue.Queue()
    reader = threading.Thread(target=lambda:messages.put(process.stdout.readline()),daemon=True)
    reader.start()
    try:
        message = json.loads(messages.get(timeout=35))
        require(message.get('checkpoint')==phase and message.get('pid')==process.pid,'CHILD_CHECKPOINT_MISSING')
        process.kill()  # Only this diagnostic's owned Popen handle, never by process name.
        process.communicate(timeout=10)
        require(process.returncode != 0, 'CHILD_NOT_TERMINATED')
        result = recover_observation(fixture(work,create=False),phase)
        result.update(child_pid=process.pid,child_exit_code=process.returncode,
                      termination='parent TerminateProcess; not power loss', copied_test_database=True)
        return result
    finally:
        if process.poll() is None: process.kill(); process.communicate(timeout=10)
        reader.join(2)
        for stream in (process.stdout,process.stderr):
            if stream: stream.close()


def junction(link, target):
    run = subprocess.run([os.environ['SystemRoot']+'/System32/cmd.exe','/d','/c','mklink','/J',str(link),str(target)],
        capture_output=True,timeout=10,creationflags=subprocess.CREATE_NO_WINDOW)
    require(run.returncode==0 and link.lstat().st_file_attributes & 0x400, 'JUNCTION_UNAVAILABLE')


def artifact_fixture(work):
    from app.flow.artifact_store import ArtifactStore
    from app.flow.artifacts import Artifact
    approved = work/'approved'; approved.mkdir()
    store = ArtifactStore(project_root=work,roots={'diagnostic':approved})
    artifact = Artifact(1,'synthetic','synthetic','synthetic','security_diagnostic',
        'fake_metadata','diagnostic','fixture.json',hashlib.sha256(DATA).hexdigest(),len(DATA),'application/json')
    store.publish(artifact,DATA)
    return store, artifact, approved


def path_checks(work):
    from app.flow.artifacts import ArtifactError
    from app.flow.artifact_store import ArtifactStore, ArtifactStoreError
    work.mkdir(); store, artifact, approved = artifact_fixture(work)
    outside = work/'outside'; outside.mkdir(); (outside/'fixture.json').write_bytes(DATA)
    results = []
    for spelling in ('../escape.json','C:/escape.json','//server/share','fixture.json:stream'):
        try: store.resolve('diagnostic',spelling)
        except ArtifactError: results.append(row('path_escape','passed',input=spelling))
        else: results.append(row('path_escape','failed',input=spelling))
    os.link(approved/'fixture.json',work/'hardlink.json')
    try: store.verify(artifact)
    except ArtifactStoreError: results.append(row('hardlink','passed',links=(approved/'fixture.json').stat().st_nlink))
    else: results.append(row('hardlink','failed'))
    # Leave linked fixtures for evidence; create separate roots for other cases.
    for name, creator in (('symlink',lambda p:p.symlink_to(outside,target_is_directory=True)),
                          ('junction',lambda p:junction(p,outside))):
        alias = work/name
        try: creator(alias)
        except OSError as error:
            results.append(row(name,'not_performed',winerror=getattr(error,'winerror',None))); continue
        except DiagnosticError as error:
            results.append(row(name,'not_performed',code=str(error))); continue
        try: ArtifactStore(project_root=work,roots={'alias':alias})
        except ArtifactError: results.append(row(name,'passed',reparse_observed=bool(alias.lstat().st_file_attributes & 0x400)))
        else: results.append(row(name,'failed'))
    race_root=work/'race'; race_root.mkdir()
    race_store, item, root = artifact_fixture(race_root)
    race_out= race_root/'outside'; race_out.mkdir(); (race_out/'fixture.json').write_bytes(DATA)
    entered, switched = threading.Event(), threading.Event()
    errors, opened = [], []
    def attacker():
        if not entered.wait(10): errors.append('GATE_TIMEOUT'); switched.set(); return
        try: root.rename(race_root/'saved_approved'); junction(root,race_out)
        except Exception as error: errors.append(type(error).__name__)
        finally: switched.set()
    thread = threading.Thread(target=attacker); thread.start()
    original_resolve, original_open = race_store.resolve, Path.open
    count=0
    def resolve(*args):
        nonlocal count
        path=original_resolve(*args); count+=1
        if count==1:
            entered.set(); require(switched.wait(12),'RACE_TIMEOUT')
        return path
    def observe(path,*args,**kwargs):
        stream=original_open(path,*args,**kwargs)
        if path==root/'fixture.json':
            import msvcrt
            kernel=ctypes.WinDLL('kernel32',use_last_error=True)
            function=kernel.GetFinalPathNameByHandleW
            function.argtypes=[ctypes.c_void_p,ctypes.c_wchar_p,ctypes.c_uint32,ctypes.c_uint32]
            function.restype=ctypes.c_uint32
            buffer=ctypes.create_unicode_buffer(32768)
            if not function(msvcrt.get_osfhandle(stream.fileno()),buffer,len(buffer),0):
                stream.close(); raise DiagnosticError('FINAL_PATH_QUERY_FAILED')
            opened.append(os.path.normcase(str(Path(buffer.value.removeprefix('\\\\?\\'))))
                          ==os.path.normcase(str(race_out/'fixture.json')))
        return stream
    rejected=False
    try:
        with patch.object(race_store,'resolve',side_effect=resolve), patch.object(Path,'open',new=observe):
            try: race_store.verify(item)
            except (ArtifactError,ArtifactStoreError,OSError): rejected=True
    finally: entered.set(); thread.join(15)
    require(not thread.is_alive(),'RACE_THREAD_NOT_TERMINATED')
    results.append(row('toctou_directory_swap','exposure_observed' if any(opened) else
        ('not_performed' if errors else 'passed' if rejected else 'failed'),
        outside_read_observed=any(opened),operation_rejected=rejected,attacker_errors=errors,
        scope='synthetic byte-identical file in another temporary root; no user files'))
    return results


def raw_worker(work, mode):
    # Intentionally NO Store constructors: those would acquire the barrier and
    # only test constructor contention instead of an obsolete/raw writer.
    meta=json.loads((work/'fixture.json').read_text(encoding='utf-8'))
    require(meta.get('diagnostic')=='sandbox_security_recovery_v1','FIXTURE_REQUIRED')
    if mode=='raw_sql':
        path=local(work/'execution'/'executions.sqlite3')
        with closing(sqlite3.connect(path.as_uri()+'?mode=rw',uri=True)) as db:
            with db: db.execute('UPDATE store_metadata SET store_id=?',(uuid4().hex,))
    elif mode=='raw_json':
        source = work/'old_coordinator.json'
        temporary = work/'raw.tmp'; temporary.write_bytes(source.read_bytes())
        os.replace(temporary,local(work/'coordinator'/'online_cost_coordination.json'))


def raw_checks(work):
    work.mkdir(); f=fixture(work,create=True)
    old=f.coordinator.path.read_bytes()
    result=f.controller.execute(f.request)
    require(result.status=='internal_consumed','RAW_FIXTURE_NOT_READY')
    (work/'old_coordinator.json').write_bytes(old)
    results=[]
    for mode in ('raw_sql','raw_json'):
        with f.barrier.hold():
            run=subprocess.run(child_command(work,mode),capture_output=True,timeout=35,
                               creationflags=subprocess.CREATE_NO_WINDOW)
        require(run.returncode==0,'RAW_WRITER_FAILED')
        if mode=='raw_sql':
            integrity=f.store.verify_integrity()
            results.append(row('raw_sql_writer','exposure_observed',barrier_bypassed=True,
                integrity_still_valid=integrity.ok,scope='synthetic DB metadata replacement, not arbitrary service authority'))
        else:
            observed=f.controller.inspect(f.request)
            results.append(row('legacy_json_writer_emulation','exposure_observed',barrier_bypassed=True,
                controller_status=observed.status,controller_code=observed.code,
                consumption_count=f.store.verify_integrity().consumption_count,
                actual_old_binary_tested=False,old_valid_json_overwrote_new_state=True))
    return results


def run():
    identity()
    reference_path=Path(__file__).with_name('chromium-offline-project.wsb')
    reference=read_reference(reference_path)
    base=local(Path(os.environ['LOCALAPPDATA'])/'SunnyAIReels'/'security_checks')
    base.mkdir(parents=True,exist_ok=True); local(base)
    work=local(base/uuid4().hex); work.mkdir(exist_ok=False)
    report=dict(schema_version=1,work_directory=str(work),reference=reference,results=[],
        executed=False,submission_allowed=False,browser_executed=False,network_probe_executed=False,
        proves_all_external_network_blocked=False,reference_is_running_vm_attestation=False)
    source_root=Path(__file__).resolve().parents[1]/'app'/'flow'
    report['source_hashes']={name:hashlib.sha256((source_root/name).read_bytes()).hexdigest()
        for name in ('online_execution_barrier.py','online_execution_store.py','online_execution_controller.py',
            'online_execution_contract.py','online_browser_port.py','online_cost_coordinator.py',
            'cost_ledger.py','online_run_store.py','online_approval_store.py','online_runner.py',
            'online_preflight.py','artifact_store.py')}
    before=after=None
    before_error=after_error=None
    before_diagnostics,after_diagnostics={},{}
    try:
        try:
            before=NET._security_snapshot(reference_path,diagnostics=before_diagnostics)
        except Exception as error:
            before_error=NET._snapshot_error(error)
            raise
        require(NET._eligible(before),'SECURITY_PREFLIGHT_FAILED')
        report['results'].append(row('sandbox_reference','passed',clipboard=reference['settings']['ClipboardRedirection']))
        for name, operation in (
            ('acl',lambda:acl_check(work)),
            ('online_internal_integration',lambda:integration_check(work/'integration')),
            ('path_checks',lambda:path_checks(work/'paths')),
            ('raw_checks',lambda:raw_checks(work/'raw_writers'))):
            print(json.dumps(dict(event='case_start',case=name)),flush=True)
            try:
                result=operation()
                report['results'].extend(result if type(result) is list else [result])
            except Exception as error: report['results'].append(failure(name,error))
        seed_root=work/'seed'; seed_root.mkdir(); seed_fixture=fixture(seed_root,create=True)
        seed=seed_fixture.store.path
        seed_sha=hashlib.sha256(seed.read_bytes()).hexdigest()
        crashes=work/'crashes'; crashes.mkdir()
        for phase in PHASES:
            print(json.dumps(dict(event='case_start',case=phase)),flush=True)
            try: report['results'].append(crash_check(crashes/phase,phase,seed))
            except Exception as error: report['results'].append(failure(phase,error))
        require(hashlib.sha256(seed.read_bytes()).hexdigest()==seed_sha,'TEST_SEED_CHANGED')
    except Exception as error: report['results'].append(failure('preflight_or_setup',error))
    finally:
        try: after=NET._security_snapshot(reference_path,diagnostics=after_diagnostics)
        except Exception as error:
            after_error=NET._snapshot_error(error)
            report['results'].append(failure('security_after',error))
    report.update(security_before=before,security_after=after,
        security_before_error=before_error,security_after_error=after_error,
        security_before_diagnostics=before_diagnostics,security_after_diagnostics=after_diagnostics,
        security_unchanged=bool(before and after and before==after),
        wsb_sha256_after=hashlib.sha256(reference_path.read_bytes()).hexdigest())
    report['exit_code']=result_code(report['results'],unchanged=report['security_unchanged']
        and report['wsb_sha256_after']==reference['sha256'])
    report['status']={0:'passed',1:'failed',2:'review_required',3:'incomplete'}[report['exit_code']]
    evidence=work/'evidence.json'; report['evidence_file']=str(evidence)
    with evidence.open('x',encoding='utf-8') as stream: json.dump(report,stream,sort_keys=True,indent=2)
    return report


def main(argv=None):
    parser=argparse.ArgumentParser(description='Sandbox-only local security/recovery diagnostic; never network probes')
    parser.add_argument('--security-recovery-test',action='store_true')
    parser.add_argument('--approve-local-diagnostics',action='store_true')
    parser.add_argument('--child',choices=(*PHASES,'raw_sql','raw_json'))
    parser.add_argument('--work',type=Path)
    args=parser.parse_args(argv)
    try:
        identity()  # Before work creation, ACL commands, DB access or subprocesses.
        if args.child:
            require(args.work is not None,'CHILD_WORK_REQUIRED')
            work=local(args.work)
            allowed=local(Path(os.environ['LOCALAPPDATA'])/'SunnyAIReels'/'security_checks')
            require(work.is_relative_to(allowed) and work!=allowed,'CHILD_WORK_OUTSIDE_DIAGNOSTIC_ROOT')
            if args.child in PHASES: fault_worker(work,args.child)
            else: raw_worker(work,args.child)
            return 0
        require(args.security_recovery_test and args.approve_local_diagnostics,'LOCAL_DIAGNOSTIC_OPT_IN_REQUIRED')
        report=run(); print(json.dumps(report,sort_keys=True)); return report['exit_code']
    except Exception as error:
        print(json.dumps(dict(code=str(error) if type(error) is DiagnosticError else 'DIAGNOSTIC_SETUP_FAILED',
                              error_type=type(error).__name__,executed=False,submission_allowed=False)))
        return 1


if __name__=='__main__': raise SystemExit(main())
