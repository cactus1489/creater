"""Explicit Sandbox-only local Runtime check; never invoked by unit discovery."""
import argparse
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

from app.flow.online_approval import OnlineApproval
from app.flow.online_execution_barrier import OnlineExecutionBarrier
from app.flow.online_approval_store import OnlineApprovalStore
from app.flow.online_preflight import PreflightRequest
from app.flow.online_run_store import OnlineRunStore
from app.flow.online_runner import OnlinePlan, run_online_prepare
from app.flow.online_browser_port import OnlineBrowserPort
from app.flow.playwright_runtime import LocalPlaywrightRuntime, LocalRuntimeConfig, LocalRuntimeError, FIXTURE_HTML, _sandbox_guard
from app.flow.artifact_store import ArtifactStore
from app.flow.runtime_artifact_registration import capture_and_register_runtime_fixture


def run_check(*, approved=False, register_artifact=False):
    if approved is not True: raise LocalRuntimeError('LOCAL_RUNTIME_APPROVAL_REQUIRED')
    if type(register_artifact) is not bool: raise LocalRuntimeError('LOCAL_RUNTIME_ARTIFACT_MODE_INVALID')
    if os.environ.get('USERNAME') != 'WDAGUtilityAccount':
        raise LocalRuntimeError('LOCAL_RUNTIME_SANDBOX_REQUIRED')
    config = LocalRuntimeConfig(Path(os.environ['SUNNY_SESSION_ROOT']),
        Path(os.environ['SUNNY_CHROMIUM_EXECUTABLE']),'runtime_'+uuid4().hex)
    _sandbox_guard(config)  # Reject before creating check state or any browser.
    work=config.session_root/'runtime_checks'/config.profile_name
    for folder in (work/'approvals',work/'runs'): folder.mkdir(parents=True,exist_ok=False)
    domain_paths={role:work/name for role,name in (
        ('approval','approvals'),('run','runs'),('ledger','ledger'),
        ('coordinator','coordinator'),('execution','execution'))}
    for folder in domain_paths.values(): folder.mkdir(exist_ok=True)
    barrier=OnlineExecutionBarrier.initialize(work,stores=domain_paths,purpose='local_diagnostic')
    approvals, runs = OnlineApprovalStore(work/'approvals'), OnlineRunStore(work/'runs')
    now=datetime.now(timezone.utc)
    task_key=hashlib.sha256(FIXTURE_HTML.encode()).hexdigest()
    session=config.profile_name
    # This explicit CLI flag authorizes only a local browser diagnostic. Never
    # grant network/login/prompt/upload/generation/download, or claim consent proof.
    approval=OnlineApproval(session,'local_fixture','local_fixture',task_key,session,1,
        now.isoformat(),(now+timedelta(minutes=15)).isoformat(),browser=True)
    approvals.save(approval,expected_revision=0)
    plan=OnlinePlan('local_fixture','local_fixture',task_key,session,('browser',))
    request=PreflightRequest(session,1,'local_fixture','local_fixture',task_key,session,('browser',))
    prepared=run_online_prepare(store=approvals,run_store=runs,job_id=session,plan=plan,request=request)
    if prepared.status!='prepare_only': raise LocalRuntimeError('LOCAL_RUNTIME_PREPARE_FAILED')
    runtime=LocalPlaywrightRuntime(config)
    port=OnlineBrowserPort(barrier=barrier,approval_store=approvals,run_store=runs,job_id=session,plan_id=prepared.plan_id,
        plan=plan,request=request,runtime_factory=lambda:runtime)
    try:
        started=port.start()
        if not started.ok: raise LocalRuntimeError('LOCAL_RUNTIME_PORT_START_FAILED')
        if port.start().ok: raise LocalRuntimeError('LOCAL_RUNTIME_DUPLICATE_START')
        if not port.session_active(): raise LocalRuntimeError('LOCAL_RUNTIME_PAGE_INACTIVE')
        registration = None
        if register_artifact:
            context = dict(run_directory=str(runs.directory), job_id=session,
                           artifact_root=str(config.temporary_path), root_id='local_runtime')
            print(json.dumps({'registration_context':context}),flush=True)
            store=ArtifactStore(project_root=work,roots={},
                                sandbox_roots={'local_runtime':config.temporary_path})
            registered=capture_and_register_runtime_fixture(run_store=runs,job_id=session,
                artifact_store=store,root_id='local_runtime',port=port)
            if not registered.ok: raise LocalRuntimeError(registered.code)
            checked=registered.capture_result
            registration={**context, 'artifact_id':registered.artifact.artifact_id,
                'kind':registered.artifact.kind, 'artifact_registered':registered.artifact_registered,
                'run_linked':registered.run_linked, 'status':registered.status}
        else:
            checked=port.check_local_fixture()
        if not checked.ok or checked.local_evidence is None:
            raise LocalRuntimeError('LOCAL_RUNTIME_PORT_FIXTURE_FAILED')
        result={'checks':['PAGE_OK','DOM_OK','PNG_OK','DUPLICATE_START_BLOCKED'],
                'evidence':asdict(checked.local_evidence),'profile_name':session,
                'simulated_only':checked.simulated_only,'executed':checked.executed,
                'external_requests_attempted':False}
        if registration is not None:
            result['registration']=registration
            result['checks'].append('ARTIFACT_OK')
    finally:
        closed=port.close()
        if not closed.ok: closed=port.close()
        if not closed.ok: raise LocalRuntimeError('LOCAL_RUNTIME_CLEANUP_FAILED')
    if port.session_active(): raise LocalRuntimeError('LOCAL_RUNTIME_CLEANUP_FAILED')
    with runs.session_lock(session): pass
    result['checks'].append('CLEANUP_OK')
    return result


def main(argv=None):
    parser=argparse.ArgumentParser(description='Network-disabled Sandbox local Chromium fixture check')
    parser.add_argument('--local-runtime-test',action='store_true')
    parser.add_argument('--approve-browser-launch',action='store_true')
    parser.add_argument('--register-artifact',action='store_true',help='Register fixed local PNG and bind a receipt to the prepared job')
    args=parser.parse_args(argv)
    if not args.local_runtime_test:
        print('LOCAL_RUNTIME_TEST_REQUIRED');return 1
    try: result=run_check(approved=args.approve_browser_launch,register_artifact=args.register_artifact)
    except LocalRuntimeError as error:
        print(str(error));return 1
    except Exception:
        print('LOCAL_RUNTIME_CHECK_FAILED');return 1
    print(json.dumps(result,ensure_ascii=True));return 0


if __name__=='__main__':raise SystemExit(main())
