"""Internal simulation ONLY. No transport, browser, submitter or payload reader.

One outer barrier spans validation, local accounting intent and SQLite consumption.
Independent commits remain independent. Recovery never consumes an unused attempt.
"""
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
import hashlib
import os

from app.flow.online_approval import canonical, parse_json
from app.flow.online_approval_store import OnlineApprovalStore, ApprovalConflict
from app.flow.online_runner import run_online_prepare
from app.flow.online_run_store import OnlineRunStore, OnlineRunRecord
from app.flow.cost_ledger import CostLedger, LedgerBusy
from app.flow.online_cost_coordinator import OnlineCostCoordinator, CostBinding, CoordinationBusy
from app.flow.online_execution_contract import ExecutionBinding, ExecutionState, OnlineExecutionContract
from app.flow.online_execution_store import OnlineExecutionStore, ExecutionStoreBusy
from app.flow.online_execution_barrier import (OnlineExecutionBarrier, BarrierError, BarrierBusy,
    writer_guard, validate_store)
from app.flow.state_store import StoreBusy


class ControllerError(ValueError):
    pass


def _need(condition,code):
    if not condition: raise ControllerError(code)


def reservation_reference(*,domain_id,ledger_directory,cost_binding):
    """Stable local reference to a Ledger job, NOT a native reservation identifier."""
    data=dict(domain_id=domain_id,ledger_directory=os.path.normcase(str(ledger_directory)),
              ledger_job_id=cost_binding.job_id,cost_binding_id=cost_binding.binding_id)
    return 'reservation_'+hashlib.sha256(canonical(data).encode()).hexdigest()


@dataclass(frozen=True)
class ExecutionRequest:
    cost_binding: CostBinding
    execution_binding: ExecutionBinding
    generation_spec_json: str

    def __post_init__(self):
        try:
            _need(type(self.cost_binding) is CostBinding and type(self.execution_binding) is ExecutionBinding,
                  'CONTROLLER_INVALID_REQUEST')
            replace(self.cost_binding); replace(self.execution_binding)
            spec=parse_json(self.generation_spec_json)
            _need(type(spec) is dict and set(spec)=={'schema_version','plan','request','settings'}
                  and type(spec['schema_version']) is int and spec['schema_version']==1
                  and type(spec['settings']) is dict and len(self.generation_spec_json.encode())<=16384
                  and canonical(spec)==self.generation_spec_json,'CONTROLLER_INVALID_SPEC')
        except (ValueError,TypeError,KeyError,OverflowError):
            raise ControllerError('CONTROLLER_INVALID_REQUEST') from None


@dataclass(frozen=True)
class ControllerResult:
    status: str
    code: str
    checkpoint: str = 'validation'
    logical_job_id: str = ''
    online_job_id: str = ''
    plan_id: str = ''
    approval_revision: int | None = None
    ledger_revision: int | None = None
    run_revision: int | None = None
    coordination_revision: int | None = None
    contract_revision: int | None = None
    attempt_consumed: bool | None = None
    commit_outcome: str = 'unknown'
    retryable: bool = False
    recovery_available: bool = False
    duplicate: bool = False
    manual_review_persisted: bool = False

    @property
    def executed(self): return False

    @property
    def submission_allowed(self): return False

    @property
    def simulated_only(self): return True


class OnlineExecutionController:
    def __init__(self,*,barrier,approval_store,run_store,ledger,coordinator,execution_store,clock=None):
        _need(type(barrier) is OnlineExecutionBarrier and type(approval_store) is OnlineApprovalStore
              and type(run_store) is OnlineRunStore and type(ledger) is CostLedger
              and type(coordinator) is OnlineCostCoordinator and type(execution_store) is OnlineExecutionStore
              and (clock is None or callable(clock)),'CONTROLLER_INVALID_STORES')
        self.barrier,self.approvals,self.runs=barrier,approval_store,run_store
        self.ledger,self.coordinator,self.executions=ledger,coordinator,execution_store
        self.clock=clock or (lambda:datetime.now(timezone.utc))

    def _domain(self):
        _need(self.barrier.purpose in ('test','local_diagnostic'),'CONTROLLER_INTERNAL_DOMAIN_REQUIRED')
        for store,role in ((self.approvals,'approval'),(self.runs,'run'),(self.ledger,'ledger'),
                           (self.coordinator,'coordinator'),(self.executions,'execution')):
            validate_store(store,role,ControllerError)
            try:
                with writer_guard(store.directory,role) as domain:
                    _need(domain.directory==self.barrier.directory and domain.domain_id==self.barrier.domain_id,
                          'CONTROLLER_DOMAIN_MISMATCH')
            except BarrierError:
                raise ControllerError('CONTROLLER_DOMAIN_MISMATCH') from None

    def _request(self,request):
        _need(type(request) is ExecutionRequest,'CONTROLLER_INVALID_REQUEST')
        replace(request)
        cost,scope=request.cost_binding,request.execution_binding
        _need((scope.logical_job_id,scope.online_job_id,scope.plan_id,scope.approval_id,scope.approval_revision)==(
            cost.logical_operation_id,cost.job_id,cost.plan_id,cost.request.approval_id,cost.request.expected_revision),
            'CONTROLLER_BINDING_MISMATCH')
        spec=parse_json(request.generation_spec_json)
        _need(canonical(spec['plan'])==canonical(asdict(cost.plan))
              and canonical(spec['request'])==canonical(asdict(cost.request))
              and hashlib.sha256(request.generation_spec_json.encode()).hexdigest()==scope.generation_spec_hash,
              'CONTROLLER_SPEC_MISMATCH')
        _need((cost.amount,cost.max_cost,cost.currency,scope.reservation_amount,scope.reservation_currency)==(
            scope.approved_max_cost,scope.approved_max_cost,scope.approved_currency,
            scope.approved_max_cost,scope.approved_currency) and self.ledger.currency==scope.approved_currency,
            'CONTROLLER_COST_MISMATCH')
        expected=reservation_reference(domain_id=self.barrier.domain_id,
            ledger_directory=self.ledger.directory,cost_binding=cost)
        _need(scope.cost_reservation_id==expected,'CONTROLLER_RESERVATION_MISMATCH')

    def _approval(self,request):
        cost,scope=request.cost_binding,request.execution_binding
        prepared=run_online_prepare(store=self.approvals,plan=cost.plan,request=cost.request,clock=self.clock)
        _need(prepared.status=='prepare_only',prepared.code)
        _need(prepared.plan_id==scope.plan_id,'CONTROLLER_PLAN_MISMATCH')
        try: approval=self.approvals.load(scope.approval_id,revision=scope.approval_revision)
        except ApprovalConflict:
            raise ControllerError('ONLINE_REVISION_MISMATCH') from None
        _need(approval.schema_version==2,'CONTROLLER_COST_APPROVAL_REQUIRED')
        _need((approval.approved_max_cost,approval.approved_currency,approval.generation_spec_hash)==(
            scope.approved_max_cost,scope.approved_currency,scope.generation_spec_hash),
            'CONTROLLER_COST_APPROVAL_MISMATCH')

    @staticmethod
    def _optional(call,missing):
        try: return call()
        except ValueError as error:
            if str(error)==missing: return None
            raise

    def _observe(self,request):
        scope=request.execution_binding
        return dict(
            execution=self._optional(lambda:self.executions.get(scope.logical_job_id),'EXECUTION_STORE_NOT_FOUND'),
            coordination=self._optional(lambda:self.coordinator.get(scope.online_job_id),'ONLINE_COST_RECORD_NOT_FOUND'),
            ledger=self._optional(lambda:self.ledger.get(scope.online_job_id),'COST_LEDGER_JOB_NOT_FOUND'),
            run=self._optional(lambda:self.runs.get(scope.online_job_id),'ONLINE_RUN_NOT_FOUND'))

    def _match(self,request,current):
        execution,record=current['execution'],current['coordination']
        if execution is not None:
            _need(execution.binding==request.execution_binding,'CONTROLLER_EXECUTION_CONFLICT')
        if record is not None:
            _need(record.binding==request.cost_binding
                  and record.execution_scope==canonical(asdict(request.execution_binding)),
                  'CONTROLLER_EXECUTION_CONFLICT')
        elif current['ledger'] is not None:
            raise ControllerError('CONTROLLER_UNOWNED_LEDGER')

    def _intent(self,request,current):
        cost,scope=request.cost_binding,request.execution_binding
        ledger,run,record=current['ledger'],current['run'],current['coordination']
        _need(ledger is not None and run is not None and record is not None,'CONTROLLER_STATE_MISMATCH')
        _need((ledger.job_id,ledger.currency,ledger.reserved_amount,ledger.max_cost,ledger.state,ledger.revision)==(
            cost.job_id,cost.currency,cost.amount,cost.max_cost,'submission_unknown',2),'CONTROLLER_LEDGER_MISMATCH')
        history=self.ledger.history(cost.job_id)
        _need(len(history)==2 and history[0].reason==cost.reservation_reason
              and history[0].revision==1 and history[0].state=='reserved'
              and history[-1]==ledger and ledger.reason=='local_simulation_intent',
              'CONTROLLER_LEDGER_OWNERSHIP_MISMATCH')
        expected=OnlineRunRecord(scope.plan_id,scope.online_job_id,
            replace(cost.plan,actions=tuple(sorted(cost.plan.actions))),scope.approval_id,
            scope.approval_revision,state='submitted_unknown',revision=2)
        _need(run==expected and record.cost_revision==2 and record.run_revision==2,
              'CONTROLLER_RUN_MISMATCH')

    @staticmethod
    def _result(request,current,status,code,checkpoint,**options):
        scope=request.execution_binding
        execution,record,ledger,run=(current[name] for name in ('execution','coordination','ledger','run'))
        consumed=execution.attempt_consumed if execution is not None else False
        return ControllerResult(status,code,checkpoint,scope.logical_job_id,scope.online_job_id,scope.plan_id,
            scope.approval_revision,ledger.revision if ledger else None,run.revision if run else None,
            record.revision if record else None,execution.revision if execution else None,consumed,
            ('unknown' if consumed is None else 'consumed_observed' if consumed else 'unconsumed_observed'),**options)

    def _known(self,request,current,*,recover,checkpoint):
        self._match(request,current)
        execution,record=current['execution'],current['coordination']
        if execution is not None and execution.attempt_consumed is True:
            self._intent(request,current)
            _need(execution.state is ExecutionState.ATTEMPT_CONSUMED and execution.revision==4
                  and record.phase in ('execution_consumption_pending','execution_consumed'),
                  'CONTROLLER_CONSUMED_STATE_MISMATCH')
            if record.phase=='execution_consumed':
                _need(record.execution_revision==execution.revision,'CONTROLLER_LINK_MISMATCH')
                return self._result(request,current,'already_consumed','CONTROLLER_DUPLICATE_CONSUMED',checkpoint,duplicate=True)
            if recover:
                linked=self.coordinator.mark_execution_consumed(request.cost_binding,request.execution_binding,self.executions)
                _need(linked.status=='execution_consumed','CONTROLLER_LINK_PENDING')
                current=self._observe(request)
                self._match(request,current); self._intent(request,current)
                _need(current['coordination'].phase=='execution_consumed','CONTROLLER_LINK_PENDING')
                return self._result(request,current,'consumed_reconciled','CONTROLLER_LINK_RECOVERED',checkpoint,duplicate=True)
            return self._result(request,current,'consumed_link_pending','CONTROLLER_LINK_PENDING',checkpoint,recovery_available=True)
        if any(value is not None for value in current.values()):
            if recover:
                persisted=False
                if record is not None:
                    reviewed=self.coordinator.review_execution(request.cost_binding,request.execution_binding)
                    persisted=reviewed.manual_review_persisted
                    current=self._observe(request)
                return self._result(request,current,'manual_review_required','CONTROLLER_UNCONSUMED_RECOVERY_BLOCKED',
                    checkpoint,manual_review_persisted=persisted)
            return self._result(request,current,'recovery_required','CONTROLLER_PARTIAL_RECORD_EXISTS',checkpoint,recovery_available=True)
        return self._result(request,current,'not_started','CONTROLLER_NOT_STARTED',checkpoint)

    def _fault(self,request,code,checkpoint):
        current=None
        try:
            current=self._observe(request); self._match(request,current)
            result=self._known(request,current,recover=False,checkpoint=checkpoint)
            if result.status in ('already_consumed','consumed_link_pending'):
                return replace(result,code=code)
            if result.status=='not_started':
                return replace(result,status='denied',code=code,
                    retryable=code in ('CONTROLLER_STORE_BUSY','ONLINE_RUN_STORE_BUSY','ONLINE_APPROVAL_STORE_BUSY'))
            return replace(result,code=code)
        except ControllerError as error:
            if str(error) in ('CONTROLLER_EXECUTION_CONFLICT','CONTROLLER_UNOWNED_LEDGER'):
                return ControllerResult('denied',str(error),checkpoint)
            if current is not None:
                return self._result(request,current,'manual_review_required',str(error),checkpoint,
                                    recovery_available=True)
            return ControllerResult('outcome_unknown',code,checkpoint,recovery_available=True)
        except Exception:
            return ControllerResult('outcome_unknown',code,checkpoint,recovery_available=True)

    def _run(self,request,mode):
        if type(request) is not ExecutionRequest: return ControllerResult('denied','CONTROLLER_INVALID_REQUEST')
        checkpoint='validation'
        try:
            with self.barrier.hold():
                try:
                    self._domain(); self._request(request)
                    if mode!='inspect': self._approval(request)
                    self.executions.verify_integrity()  # Never initialize implicitly.
                    current=self._observe(request); self._match(request,current)
                    if mode!='execute':
                        checkpoint=mode
                        return self._known(request,current,recover=mode=='recover',checkpoint=mode)
                    # An existing exact prepared Run alone may be reused; all other
                    # partial/consumed states require observation/reconciliation.
                    run=current['run']
                    if any(current[name] is not None for name in ('execution','coordination','ledger')):
                        checkpoint='existing_record'
                        return self._known(request,current,recover=False,checkpoint=checkpoint)
                    cost,scope=request.cost_binding,request.execution_binding
                    expected=OnlineRunRecord(scope.plan_id,scope.online_job_id,
                        replace(cost.plan,actions=tuple(sorted(cost.plan.actions))),scope.approval_id,scope.approval_revision)
                    _need(run is None or run==expected,'CONTROLLER_RUN_MISMATCH')
                    checkpoint='run_prepare'
                    prepared=run_online_prepare(store=self.approvals,plan=cost.plan,request=cost.request,
                        run_store=self.runs,job_id=scope.online_job_id,clock=self.clock)
                    _need(prepared.status=='prepare_only',prepared.code)
                    checkpoint='cost_intent'
                    coordinated=self.coordinator.coordinate_execution(cost,scope)
                    _need(coordinated.status=='intent_recorded','CONTROLLER_COORDINATOR_INCOMPLETE')
                    current=self._observe(request); self._match(request,current); self._intent(request,current)
                    history=self.ledger.history(scope.online_job_id)
                    contract=OnlineExecutionContract.prepare(scope,ledger_revision=history[0].revision)
                    contract=contract.transition('reserved',expected_revision=1,scope=scope)
                    contract=contract.transition('submission_intent',expected_revision=2,scope=scope,
                        ledger_revision=current['ledger'].revision)
                    checkpoint='contract_register'
                    self.executions.register(contract)
                    checkpoint='consume_pending'
                    pending=self.coordinator.mark_execution_pending(cost,scope,self.executions)
                    _need(pending.status=='execution_consumption_pending','CONTROLLER_CHECKPOINT_FAILED')
                    self._approval(request)  # Includes expiry, fixed revision and cost/spec scope.
                    current=self._observe(request); self._match(request,current); self._intent(request,current)
                    _need(current['coordination'].phase=='execution_consumption_pending'
                          and current['execution'].to_json()==contract.to_json(),'CONTROLLER_STATE_MISMATCH')
                    checkpoint='consume'
                    consumed=self.executions.consume_attempt(scope.logical_job_id,expected_revision=contract.revision,
                        scope=scope,submission_attempt_id=scope.submission_attempt_id)
                    _need(consumed.changed and consumed.contract.attempt_consumed is True,'CONTROLLER_CONSUME_UNCONFIRMED')
                    checkpoint='link_consumed'
                    linked=self.coordinator.mark_execution_consumed(cost,scope,self.executions)
                    _need(linked.status=='execution_consumed','CONTROLLER_LINK_PENDING')
                    current=self._observe(request)
                    result=self._known(request,current,recover=False,checkpoint='done')
                    _need(result.status=='already_consumed','CONTROLLER_READBACK_MISMATCH')
                    return replace(result,status='internal_consumed',code='CONTROLLER_INTERNAL_ATTEMPT_CONSUMED',duplicate=False)
                except ControllerError as error:
                    if checkpoint=='validation':
                        return ControllerResult('denied',str(error),checkpoint,
                            retryable=str(error)=='ONLINE_APPROVAL_STORE_BUSY')
                    return self._fault(request,str(error),checkpoint)
                except (StoreBusy,LedgerBusy,ExecutionStoreBusy,CoordinationBusy):
                    return self._fault(request,'CONTROLLER_STORE_BUSY',checkpoint)
                except Exception:
                    return self._fault(request,'CONTROLLER_STORAGE_ERROR',checkpoint)
        except BarrierBusy:
            return ControllerResult('denied','CONTROLLER_BARRIER_BUSY',retryable=True)
        except BarrierError as error:
            code='CONTROLLER_LOCK_ORDER' if str(error)=='ONLINE_BARRIER_LOCK_ORDER' else 'CONTROLLER_DOMAIN_INVALID'
            if checkpoint!='validation':
                return ControllerResult('outcome_unknown',code,checkpoint,recovery_available=True)
            return ControllerResult('denied',code)
        except Exception:
            return ControllerResult('outcome_unknown','CONTROLLER_INTERNAL_ERROR',checkpoint,recovery_available=True)

    def execute(self,request): return self._run(request,'execute')

    def inspect(self,request): return self._run(request,'inspect')

    def recover(self,request): return self._run(request,'recover')
