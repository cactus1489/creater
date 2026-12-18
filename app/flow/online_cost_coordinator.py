"""LOCAL SIMULATION ONLY: bind accounting intentions, never dispatch a service.

The separate coordination lock precedes short public store operations. No Job
or Session lock is acquired here. Each cross-file boundary has a durable marker;
recovery repairs LOCAL metadata only, and never issues/reissues a submission.
All results forbid submission, including a successfully recorded local intent.
"""
from dataclasses import asdict, dataclass, fields, replace
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile

from app.flow.cost_ledger import CostLedger, CostRecord, LedgerError, LedgerBusy, LedgerConflict, LimitExceeded
from app.flow.online_approval import UploadEvidence, canonical, identifier, instant, parse_json
from app.flow.online_approval_store import OnlineApprovalStore
from app.flow.online_preflight import PreflightRequest
from app.flow.online_runner import OnlinePlan, run_online_prepare
from app.flow.online_run_store import OnlineRunRecord, OnlineRunStore, RunStoreError
from app.flow.online_execution_contract import ExecutionBinding, ExecutionState
from app.flow.online_execution_store import OnlineExecutionStore, ExecutionStoreError, ExecutionStoreBusy
from app.flow.state_store import file_lock, StoreBusy
from app.flow.online_execution_barrier import store_guard, require_writer, inner_lock_scope, validate_store, validate_append_only


class CoordinationError(ValueError):
    pass


class CoordinationBusy(CoordinationError):
    pass


class _Review(CoordinationError):
    pass


_MAX_BYTES = 1048576
_EDGES = {
    'bound': {'reservation_pending'},
    'reservation_pending': {'reserved'},
    'reserved': {'ledger_intent_pending'},
    'ledger_intent_pending': {'ledger_intent_recorded'},
    'ledger_intent_recorded': {'run_intent_pending'},
    'run_intent_pending': {'intent_recorded'},
    'intent_recorded': {'settlement_pending','execution_consumption_pending'},
    'execution_consumption_pending': {'execution_consumed'},
    'execution_consumed': set(),
    'settlement_pending': {'settled'},
    'settled': {'manual_review_required'}, 'manual_review_required': {'settlement_pending'},
}
_APPROVAL_CODES = frozenset(('ONLINE_APPROVAL_REQUIRED','ONLINE_APPROVAL_REVOKED',
    'ONLINE_APPROVAL_EXPIRED','ONLINE_REVISION_MISMATCH','ONLINE_SCOPE_MISMATCH',
    'ONLINE_PERMISSION_DENIED','ONLINE_ORIGIN_DENIED','ONLINE_PROMPT_MISMATCH',
    'ONLINE_UPLOAD_MISMATCH','ONLINE_STORAGE_DENIED','ONLINE_COST_CONTROL_REQUIRED'))


def _need(condition, code='ONLINE_COST_INVALID_DATA'):
    if not condition: raise _Review(code)


def _local(value, *, directory=False):
    path = Path(value)
    _need(path.is_absolute() and '..' not in path.parts and not str(path).startswith(('\\\\','//'))
          and not any(':' in part for part in path.parts[1:]), 'ONLINE_COST_PATH_INVALID')
    if os.name == 'nt':
        import ctypes
        _need(ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) == 3,'ONLINE_COST_PATH_INVALID')
    for part in (*reversed(path.parents),path):
        try: info = part.lstat()
        except FileNotFoundError: continue
        _need(not stat.S_ISLNK(info.st_mode) and not getattr(info,'st_file_attributes',0) & 0x400,
              'ONLINE_COST_PATH_INVALID')
        if part == path and not directory:
            _need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1,'ONLINE_COST_PATH_INVALID')
    _need(path.resolve() == path,'ONLINE_COST_PATH_INVALID')
    if directory: _need(path.is_dir() and path != Path(path.anchor),'ONLINE_COST_PATH_INVALID')
    return path


def _hash(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


@dataclass(frozen=True)
class CostBinding:
    job_id: str
    logical_operation_id: str
    plan_id: str
    plan: OnlinePlan
    request: PreflightRequest
    currency: str
    amount: str
    max_cost: str
    mode: str = 'local_simulation'

    def __post_init__(self):
        try:
            identifier(self.job_id); identifier(self.logical_operation_id)
            _need(type(self.plan_id) is str and re.fullmatch(r'online_plan_[a-f0-9]{64}',self.plan_id) is not None)
            _need(type(self.plan) is OnlinePlan and type(self.request) is PreflightRequest
                  and self.mode == 'local_simulation')
            replace(self.plan); replace(self.request)
            # Public model validates canonical exact money and currency, no IO.
            CostRecord(self.job_id,self.currency,self.amount,self.max_cost,'reserved',1,
                       '2000-01-01T00:00:00+00:00','binding_validation')
            _need(len(canonical(asdict(self)).encode('utf-8')) <= 16384)
        except (ValueError,TypeError):
            raise CoordinationError('ONLINE_COST_INVALID_BINDING') from None

    @property
    def binding_id(self): return 'online_cost_'+_hash(asdict(self))

    @property
    def reservation_reason(self): return 'coordination_'+self.binding_id


def _binding(values):
    _need(type(values) is dict and set(values) == {field.name for field in fields(CostBinding)})
    values = dict(values)
    plan, request = dict(values['plan']), dict(values['request'])
    plan['actions'] = tuple(plan['actions'])
    request['actions'],request['origins'] = tuple(request['actions']),tuple(request['origins'])
    request['uploads'] = tuple(UploadEvidence(**item) for item in request['uploads'])
    values.update(plan=OnlinePlan(**plan),request=PreflightRequest(**request))
    return CostBinding(**values)


@dataclass(frozen=True)
class CoordinationRecord:
    binding: CostBinding
    phase: str
    revision: int
    cost_revision: int | None
    run_revision: int
    cost_state: str
    run_state: str
    timestamp: str
    reason: str
    settlement_amount: str = ''
    settlement_evidence_id: str = ''
    execution_scope: str = ''
    execution_revision: int = 0

    def __post_init__(self):
        _need(type(self.binding) is CostBinding and self.phase in _EDGES
              and type(self.revision) is int and 1 <= self.revision <= 20
              and (self.cost_revision is None or type(self.cost_revision) is int and self.cost_revision > 0)
              and type(self.run_revision) is int and self.run_revision > 0
              and self.cost_state in ('','reserved','submission_unknown','cost_unknown','settled','released')
              and self.run_state in ('prepared','submitted_unknown','submitted_confirmed','completed',
                                    'failed','registration_pending','registered','manual_review_required')
              and type(self.reason) is str and re.fullmatch(r'[A-Z0-9_]{1,128}',self.reason) is not None)
        instant(self.timestamp)
        _need(type(self.execution_scope) is str and type(self.execution_revision) is int
              and 0<=self.execution_revision<=64)
        if self.execution_scope:
            parsed=parse_json(self.execution_scope)
            _need(type(parsed) is dict and canonical(asdict(ExecutionBinding(**parsed)))==self.execution_scope)
        else:
            _need(self.execution_revision==0 and self.phase not in ('execution_consumption_pending','execution_consumed'))
        if self.phase in ('execution_consumption_pending','execution_consumed'):
            _need(bool(self.execution_scope) and self.execution_revision>0)
        if self.settlement_amount or self.settlement_evidence_id:
            CostRecord(self.binding.job_id,self.binding.currency,self.binding.amount,self.binding.max_cost,
                'settled',1,self.timestamp,'settlement_validation',self.settlement_amount,self.settlement_evidence_id)


@dataclass(frozen=True)
class CoordinationResult:
    status: str
    code: str
    record: CoordinationRecord | None = None
    retryable: bool = False
    duplicate: bool = False
    recovered: bool = False
    manual_review_persisted: bool = False
    executed: bool = False
    submission_allowed: bool = False
    simulated_only: bool = True


class OnlineCostCoordinator:
    def __init__(self,directory,*,run_store,ledger,approval_store,clock=None,create=False):
        try:
            _need(type(run_store) is OnlineRunStore and type(ledger) is CostLedger
                  and type(approval_store) is OnlineApprovalStore and type(create) is bool
                  and (clock is None or callable(clock)))
            self.directory = _local(directory,directory=True)
            self.path,self.lock_path = self.directory/'online_cost_coordination.json',self.directory/'submission.lock'
            self._runs,self._ledger,self._approvals = run_store,ledger,approval_store
            self._clock = clock if clock is not None else lambda:datetime.now(timezone.utc)
            roots = [self.directory]+[_local(store.directory,directory=True) for store in (run_store,ledger,approval_store)]
            _need(all(not a.is_relative_to(b) and not b.is_relative_to(a)
                      for i,a in enumerate(roots) for b in roots[i+1:]),'ONLINE_COST_STORAGE_OVERLAP')
            self._config = dict(mode='local_simulation',run_directory=os.path.normcase(str(roots[1])),
                ledger_directory=os.path.normcase(str(roots[2])),approval_directory=os.path.normcase(str(roots[3])),
                currency=ledger.currency,total_limit=ledger.total_limit)
            with self._lock():
                if not self.path.exists():
                    _need(create,'ONLINE_COST_STORE_NOT_FOUND')
                    self._save(dict(schema_version=1,config=self._config,events=[]))
                else: self._load()
        except StoreBusy:
            raise CoordinationBusy('ONLINE_COST_BUSY') from None
        except CoordinationError: raise
        except (OSError,ValueError,TypeError):
            raise CoordinationError('ONLINE_COST_SETUP_FAILED') from None

    @contextmanager
    def _lock(self):
        validate_store(self,'coordinator',CoordinationError)
        with store_guard(self.directory,'coordinator',CoordinationError,StoreBusy):
            # Dependencies must be members of the exact SAME domain. Reentry
            # rejects cross-domain locks rather than establishing an AB/BA cycle.
            for store,role in ((self._runs,'run'),(self._ledger,'ledger'),(self._approvals,'approval')):
                validate_store(store,role,CoordinationError)
                with store_guard(store.directory,role,CoordinationError,StoreBusy): pass
            _local(self.path); _local(self.lock_path)
            with self.lock_path.open('a+b',buffering=0): pass
            _local(self.lock_path)
            with file_lock(self.lock_path,root=self.directory), inner_lock_scope(): yield

    @staticmethod
    def _latest(document):
        result = {}
        for event in document['events']:
            values = dict(event['record']); values['binding'] = _binding(values['binding'])
            record = CoordinationRecord(**values)
            result[record.binding.job_id] = record
        return result

    def _load(self):
        _local(self.path)
        with self.path.open('rb') as stream: raw = stream.read(_MAX_BYTES+1)
        _need(len(raw) <= _MAX_BYTES)
        document = parse_json(raw.decode('utf-8'))
        _need(type(document) is dict and set(document) == {'schema_version','config','events'}
              and type(document['schema_version']) is int and document['schema_version'] == 1
              and document['config'] == self._config and type(document['events']) is list)
        previous,latest,operations = _hash(self._config),{},{}
        for event in document['events']:
            _need(type(event) is dict and set(event) == {'record','previous_sha256','sha256'})
            values = event['record']
            all_fields={field.name for field in fields(CoordinationRecord)}
            _need(type(values) is dict and set(values) in (
                all_fields,all_fields-{'execution_scope','execution_revision'}))
            _need(event['previous_sha256'] == previous and event['sha256'] == _hash(dict(record=values,previous_sha256=previous)))
            values = dict(values); values['binding'] = _binding(values['binding'])
            record = CoordinationRecord(**values)
            prior = latest.get(record.binding.job_id)
            if prior is None:
                _need(record.phase == 'bound' and record.revision == 1
                      and record.binding.logical_operation_id not in operations)
                operations[record.binding.logical_operation_id] = record.binding.job_id
            else:
                _need(prior.binding == record.binding and record.revision == prior.revision+1
                      and (record.phase in _EDGES[prior.phase]
                           or record.phase == 'manual_review_required' and prior.phase not in ('settled','manual_review_required')))
                _need(record.execution_scope==prior.execution_scope
                      and record.execution_revision>=prior.execution_revision)
                if prior.settlement_evidence_id:
                    _need((record.settlement_amount,record.settlement_evidence_id)
                          == (prior.settlement_amount,prior.settlement_evidence_id))
            latest[record.binding.job_id],previous = record,event['sha256']
        return document

    def _save(self,document):
        validate_store(self,'coordinator',CoordinationError)
        require_writer(self.directory,'coordinator',CoordinationError)
        if self.path.exists(): validate_append_only(self._load(),document,CoordinationError)
        raw = canonical(document).encode('utf-8')
        _need(len(raw) <= _MAX_BYTES,'ONLINE_COST_STORE_FULL')
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.directory,prefix='.online-cost-',suffix='.tmp',delete=False) as stream:
                temporary = Path(stream.name)
                if stream.write(raw) != len(raw): raise OSError('short write')
                stream.flush(); os.fsync(stream.fileno())
            _local(self.path)
            os.replace(temporary,self.path)
            _need(canonical(self._load()) == canonical(document),'ONLINE_COST_READBACK_FAILED')
        finally:
            if temporary is not None and temporary.exists(): temporary.unlink()

    def _append(self,document,binding,phase,*,cost=None,run=None,reason='ONLINE_COST_LOCAL_CHECKPOINT',
                settlement_amount='',settlement_evidence_id='',execution_scope=None,execution_revision=None):
        prior = self._latest(document).get(binding.job_id)
        _need(prior is None or prior.phase != phase)
        now = self._clock()
        _need(type(now) is datetime and now.tzinfo is not None and now.utcoffset() is not None)
        record = CoordinationRecord(binding,phase,1 if prior is None else prior.revision+1,
            cost.revision if cost is not None else (prior.cost_revision if prior else None),
            run.revision if run is not None else (prior.run_revision if prior else 1),
            cost.state if cost is not None else (prior.cost_state if prior else ''),
            run.state if run is not None else (prior.run_state if prior else 'prepared'),
            now.astimezone(timezone.utc).isoformat(),reason,
            settlement_amount or (prior.settlement_amount if prior else ''),
            settlement_evidence_id or (prior.settlement_evidence_id if prior else ''),
            execution_scope if execution_scope is not None else (prior.execution_scope if prior else ''),
            execution_revision if execution_revision is not None else (prior.execution_revision if prior else 0))
        previous = document['events'][-1]['sha256'] if document['events'] else _hash(self._config)
        values=asdict(record)
        if not record.execution_scope:
            values.pop('execution_scope'); values.pop('execution_revision')
        payload = dict(record=values,previous_sha256=previous)
        document['events'].append({**payload,'sha256':_hash(payload)})
        if prior is None:
            # Bound admission reserves conservative room for all remaining local
            # checkpoints/settlement; do not strand held costs at a full journal.
            future = 0
            for latest in self._latest(document).values():
                if latest.phase != 'settled':
                    maximum = {**asdict(latest),'revision':20,'cost_revision':999,'run_revision':999,
                        'cost_state':'submission_unknown','run_state':'manual_review_required',
                        'phase':'manual_review_required','timestamp':'9999-12-31T23:59:59.999999+00:00',
                        'reason':'X'*128,'settlement_amount':'999999999999.999999','settlement_evidence_id':'x'*128}
                    future += (20-latest.revision)*(len(canonical(dict(record=maximum,previous_sha256='0'*64,sha256='0'*64)).encode())+1)
            _need(len(canonical(document).encode())+future <= _MAX_BYTES,'ONLINE_COST_STORE_CAPACITY')
        self._save(document)
        return record

    def _approve(self,binding):
        prepared = run_online_prepare(store=self._approvals,plan=binding.plan,request=binding.request,clock=self._clock)
        if prepared.status != 'prepare_only':
            if prepared.code == 'ONLINE_APPROVAL_STORE_BUSY': raise StoreBusy()
            raise _Review(prepared.code if prepared.code in _APPROVAL_CODES else 'ONLINE_COST_APPROVAL_DENIED')
        _need(prepared.plan_id == binding.plan_id,'ONLINE_COST_PLAN_MISMATCH')

    def _run(self,binding,*,unknown=False):
        run = self._runs.get(binding.job_id)
        expected = OnlineRunRecord(binding.plan_id,binding.job_id,
            replace(binding.plan,actions=tuple(sorted(binding.plan.actions))),
            binding.request.approval_id,binding.request.expected_revision,
            state='submitted_unknown' if unknown else 'prepared',revision=2 if unknown else 1)
        _need(run == expected,'ONLINE_COST_RUN_MISMATCH')
        return run

    def _cost(self,binding):
        try: cost = self._ledger.get(binding.job_id)
        except LedgerError as error:
            if type(error) is LedgerError and str(error) == 'COST_LEDGER_JOB_NOT_FOUND': return None
            raise
        _need(type(cost) is CostRecord and (cost.job_id,cost.currency,cost.reserved_amount,cost.max_cost)
              == (binding.job_id,binding.currency,binding.amount,binding.max_cost),'ONLINE_COST_LEDGER_MISMATCH')
        return cost

    @staticmethod
    def _reservation_reason(binding): return binding.reservation_reason

    def _owned(self,binding,cost,states):
        _need(cost is not None and cost.state in states,'ONLINE_COST_LEDGER_STATE_MISMATCH')
        history = self._ledger.history(binding.job_id)
        _need(history[0].reason == self._reservation_reason(binding)
              and history[0].state == 'reserved' and history[0].revision == 1,'ONLINE_COST_UNOWNED_COST')
        if cost.state == 'reserved': _need(cost.revision == 1 and len(history) == 1)
        if cost.state == 'submission_unknown':
            _need(cost.revision == 2 and len(history) == 2 and cost.reason == 'local_simulation_intent',
                  'ONLINE_COST_LEDGER_INTENT_MISMATCH')
        return cost

    def _record(self,binding,document):
        records = self._latest(document)
        existing = records.get(binding.job_id)
        _need(existing is None or existing.binding == binding,'ONLINE_COST_BINDING_CONFLICT')
        _need(all(row.binding.logical_operation_id != binding.logical_operation_id
                  or row.binding.job_id == binding.job_id for row in records.values()),'ONLINE_COST_BINDING_CONFLICT')
        return existing

    def _review(self,binding,code,*,execution_scope=''):
        try:
            document = self._load(); prior = self._record(binding,document)
            if prior is None:
                self._append(document,binding,'bound',execution_scope=execution_scope)
            if prior is not None and prior.phase == 'manual_review_required':
                return CoordinationResult('manual_review_required',code,prior,
                    manual_review_persisted=True)
            cost,run = None,None
            try: cost = self._cost(binding)
            except (LedgerError,CoordinationError): pass
            try:
                observed = self._runs.get(binding.job_id)
                expected = OnlineRunRecord(binding.plan_id,binding.job_id,
                    replace(binding.plan,actions=tuple(sorted(binding.plan.actions))),
                    binding.request.approval_id,binding.request.expected_revision)
                if type(observed) is OnlineRunRecord and replace(observed,state='prepared',revision=1) == expected:
                    run = observed
            except RunStoreError: pass
            record = self._append(document,binding,'manual_review_required',cost=cost,run=run,reason=code)
            return CoordinationResult('manual_review_required',code,record,manual_review_persisted=True)
        except Exception:
            return CoordinationResult('manual_review_required',code,manual_review_persisted=False)

    def _error(self,binding,error,*,execution_scope=''):
        if isinstance(error,(StoreBusy,LedgerBusy,ExecutionStoreBusy)):
            return CoordinationResult('blocked','ONLINE_COST_BUSY',retryable=True)
        if isinstance(error,LimitExceeded): return CoordinationResult('blocked','ONLINE_COST_LIMIT_EXCEEDED')
        if isinstance(error,OSError):
            return CoordinationResult('recovery_required','ONLINE_COST_STORAGE_ERROR',retryable=True)
        # Public stores wrap OS errors, including an already committed replace.
        # Their ambiguous IO/data codes are NOT evidence of a contradiction.
        # Keep the pending checkpoint; explicit recovery reads/validates again.
        if ((type(error) is LedgerError and str(error) == 'COST_LEDGER_IO_OR_DATA_ERROR')
                or (type(error) is RunStoreError and str(error) == 'ONLINE_RUN_STORE_INVALID_OR_IO_FAILED')
                or (type(error) is ExecutionStoreError and str(error) == 'EXECUTION_STORE_IO_OR_DATA_ERROR')):
            return CoordinationResult('recovery_required','ONLINE_COST_STORAGE_ERROR',retryable=True)
        if isinstance(error,_Review):
            code = str(error)
            if code in ('ONLINE_COST_BINDING_CONFLICT','ONLINE_COST_SETTLEMENT_CONFLICT',
                        'ONLINE_COST_EXECUTION_SCOPE_MISMATCH'):
                return CoordinationResult('blocked',code)
            if code in _APPROVAL_CODES:
                document = self._load()
                if binding.job_id not in self._latest(document): return CoordinationResult('blocked',code)
            return self._review(binding,code,execution_scope=execution_scope)
        return self._review(binding,'ONLINE_COST_STORE_MISMATCH',execution_scope=execution_scope)

    def _call(self,binding,operation,*,execution_scope=''):
        if type(binding) is not CostBinding:
            return CoordinationResult('blocked','ONLINE_COST_INVALID_BINDING')
        try:
            with self._lock():
                try:
                    _need(binding.currency == self._ledger.currency,'ONLINE_COST_CURRENCY_MISMATCH')
                    document = self._load()
                    return operation(document)
                except (ValueError,OSError,StoreBusy) as error:
                    return self._error(binding,error,execution_scope=execution_scope)
        except StoreBusy:
            return CoordinationResult('blocked','ONLINE_COST_BUSY',retryable=True)
        except Exception:
            return CoordinationResult('blocked','ONLINE_COST_STORAGE_ERROR')

    def coordinate(self,binding):
        return self._coordinate(binding,recover=False)

    def recover(self,binding):
        """Explicit local checkpoint recovery; never permission to retry a send."""
        return self._coordinate(binding,recover=True)

    def _coordinate(self,binding,*,recover,execution_scope=''):
        def operation(document):
            record = self._record(binding,document)
            _need(record is None or record.execution_scope==execution_scope,'ONLINE_COST_EXECUTION_SCOPE_MISMATCH')
            self._approve(binding)
            if record is None:
                _need(not recover,'ONLINE_COST_RECORD_NOT_FOUND')
                record = self._append(document,binding,'bound',execution_scope=execution_scope)
                self._run(binding)
                _need(self._cost(binding) is None,'ONLINE_COST_UNOWNED_COST')
            elif record.phase == 'settled':
                self._run(binding,unknown=True)
                cost = self._owned(binding,self._cost(binding),{'settled'})
                _need(cost.revision == record.cost_revision and cost.actual_cost == record.settlement_amount
                      and cost.evidence_id == record.settlement_evidence_id,'ONLINE_COST_SETTLEMENT_MISMATCH')
                return CoordinationResult('settled','ONLINE_COST_DUPLICATE_BLOCKED',record,duplicate=True,recovered=recover)
            elif record.phase in ('manual_review_required','settlement_pending',
                                  'execution_consumption_pending','execution_consumed'):
                return CoordinationResult(record.phase,'ONLINE_COST_RECOVERY_REQUIRES_REVIEW',record)
            elif record.phase == 'intent_recorded':
                self._run(binding,unknown=True)
                self._owned(binding,self._cost(binding),{'submission_unknown'})
                return CoordinationResult('blocked' if not recover else 'intent_recorded',
                    'ONLINE_COST_DUPLICATE_BLOCKED',record,duplicate=True,recovered=recover)
            elif not recover:
                return CoordinationResult('recovery_required','ONLINE_COST_RECOVERY_REQUIRED',record)
            while record.phase != 'intent_recorded':
                self._approve(binding)
                phase = record.phase
                if phase == 'bound':
                    self._run(binding)
                    _need(self._cost(binding) is None,'ONLINE_COST_UNOWNED_COST')
                    record = self._append(document,binding,'reservation_pending')
                elif phase == 'reservation_pending':
                    run = self._run(binding)
                    cost = self._cost(binding)
                    if cost is None:
                        returned = self._ledger.reserve(binding.job_id,amount=binding.amount,max_cost=binding.max_cost,
                            reason=self._reservation_reason(binding))
                        cost = self._cost(binding)
                        _need(returned == cost,'ONLINE_COST_LEDGER_READBACK_MISMATCH')
                    self._owned(binding,cost,{'reserved'})
                    record = self._append(document,binding,'reserved',cost=cost,run=run)
                elif phase == 'reserved':
                    run = self._run(binding)
                    cost = self._owned(binding,self._cost(binding),{'reserved'})
                    _need(cost.revision == record.cost_revision and run.revision == record.run_revision)
                    record = self._append(document,binding,'ledger_intent_pending',cost=cost,run=run)
                elif phase == 'ledger_intent_pending':
                    run = self._run(binding)
                    cost = self._owned(binding,self._cost(binding),{'reserved','submission_unknown'})
                    if cost.state == 'reserved':
                        _need(cost.revision == record.cost_revision)
                        returned = self._ledger.mark_submitted(binding.job_id,expected_revision=cost.revision,reason='local_simulation_intent')
                        cost = self._cost(binding)
                        _need(returned == cost,'ONLINE_COST_LEDGER_READBACK_MISMATCH')
                    self._owned(binding,cost,{'submission_unknown'})
                    record = self._append(document,binding,'ledger_intent_recorded',cost=cost,run=run)
                elif phase == 'ledger_intent_recorded':
                    run = self._run(binding)
                    cost = self._owned(binding,self._cost(binding),{'submission_unknown'})
                    _need(cost.revision == record.cost_revision and run.revision == record.run_revision)
                    record = self._append(document,binding,'run_intent_pending',cost=cost,run=run)
                elif phase == 'run_intent_pending':
                    cost = self._owned(binding,self._cost(binding),{'submission_unknown'})
                    _need(cost.revision == record.cost_revision)
                    run = self._runs.get(binding.job_id)
                    if run.state == 'prepared':
                        self._run(binding)
                        returned = self._runs.transition(binding.job_id,'submitted_unknown',expected_record_revision=record.run_revision)
                        run = self._run(binding,unknown=True)
                        _need(returned == run,'ONLINE_COST_RUN_READBACK_MISMATCH')
                    else: run = self._run(binding,unknown=True)
                    record = self._append(document,binding,'intent_recorded',cost=cost,run=run)
                else: raise _Review('ONLINE_COST_PHASE_MISMATCH')
            self._approve(binding)
            self._run(binding,unknown=True)
            self._owned(binding,self._cost(binding),{'submission_unknown'})
            return CoordinationResult('intent_recorded','ONLINE_COST_LOCAL_INTENT_RECORDED',record,recovered=recover)
        return self._call(binding,operation,execution_scope=execution_scope)

    @staticmethod
    def _scope(binding,execution_binding):
        _need(type(binding) is CostBinding and type(execution_binding) is ExecutionBinding)
        scope=ExecutionBinding(**asdict(execution_binding))
        _need((scope.logical_job_id,scope.online_job_id,scope.plan_id,scope.approval_id,
               scope.approval_revision,scope.reservation_amount,scope.approved_max_cost,
               scope.reservation_currency,scope.approved_currency)==(
               binding.logical_operation_id,binding.job_id,binding.plan_id,binding.request.approval_id,
               binding.request.expected_revision,binding.amount,binding.max_cost,binding.currency,binding.currency),
              'ONLINE_COST_EXECUTION_SCOPE_MISMATCH')
        return canonical(asdict(scope))

    def coordinate_execution(self,binding,execution_binding):
        """Local accounting intent, with immutable execution scope bound FIRST."""
        try: scope=self._scope(binding,execution_binding)
        except ValueError: return CoordinationResult('blocked','ONLINE_COST_EXECUTION_SCOPE_MISMATCH')
        return self._coordinate(binding,recover=False,execution_scope=scope)

    def _execution_checkpoint(self,binding,execution_binding,execution_store,*,consumed):
        def operation(document):
            scope=self._scope(binding,execution_binding)
            record=self._record(binding,document)
            _need(record is not None and record.execution_scope==scope,'ONLINE_COST_EXECUTION_SCOPE_MISMATCH')
            if type(execution_store) is not OnlineExecutionStore:
                return CoordinationResult('blocked','ONLINE_COST_EXECUTION_STORE_INVALID')
            try:
                validate_store(execution_store,'execution',CoordinationError)
                with store_guard(execution_store.directory,'execution',CoordinationError,StoreBusy):
                    current=execution_store.get(execution_binding.logical_job_id)
            except CoordinationError:
                # A rejected dependency/domain is not contradictory job evidence.
                # Do not turn a caller's invalid store into a persisted review.
                # Busy and ExecutionStore IO/data errors retain _error semantics.
                return CoordinationResult('blocked','ONLINE_COST_EXECUTION_DOMAIN_INVALID')
            _need(current.binding==execution_binding)
            cost=self._owned(binding,self._cost(binding),{'submission_unknown'})
            run=self._run(binding,unknown=True)
            _need(cost.revision==record.cost_revision and run.revision==record.run_revision)
            target='execution_consumed' if consumed else 'execution_consumption_pending'
            _need(current.attempt_consumed is consumed and current.state is
                  (ExecutionState.ATTEMPT_CONSUMED if consumed else ExecutionState.SUBMISSION_INTENT))
            if record.phase==target:
                _need(record.execution_revision==current.revision)
                return CoordinationResult(target,'ONLINE_COST_EXECUTION_CHECKPOINT_REUSED',record,duplicate=True)
            _need(record.phase==('execution_consumption_pending' if consumed else 'intent_recorded'))
            if consumed: _need(current.revision==record.execution_revision+1)
            record=self._append(document,binding,target,cost=cost,run=run,
                execution_revision=current.revision,reason='ONLINE_COST_INTERNAL_EXECUTION_CHECKPOINT')
            return CoordinationResult(target,'ONLINE_COST_EXECUTION_CHECKPOINT_RECORDED',record)
        return self._call(binding,operation)

    def mark_execution_pending(self,binding,execution_binding,execution_store):
        return self._execution_checkpoint(binding,execution_binding,execution_store,consumed=False)

    def mark_execution_consumed(self,binding,execution_binding,execution_store):
        return self._execution_checkpoint(binding,execution_binding,execution_store,consumed=True)

    def review_execution(self,binding,execution_binding):
        def operation(document):
            record=self._record(binding,document)
            _need(record is not None and record.execution_scope==self._scope(binding,execution_binding),
                  'ONLINE_COST_EXECUTION_SCOPE_MISMATCH')
            return self._review(binding,'ONLINE_COST_INTERNAL_EXECUTION_REVIEW')
        return self._call(binding,operation)

    def settle_local(self,binding,*,actual_cost,evidence_id):
        """Synthetic local accounting only; original binding survives revocation.

        No human-consent assertion, billing verification, refund or Run transition.
        This repairs accounting even if an old grant has expired/revoked.
        """
        def operation(document):
            record = self._record(binding,document)
            _need(record is None or not record.execution_scope,'ONLINE_COST_EXECUTION_SCOPE_MISMATCH')
            _need(record is not None and record.phase in ('intent_recorded','manual_review_required','settlement_pending','settled'))
            self._run(binding,unknown=True)
            cost = self._owned(binding,self._cost(binding),{'submission_unknown','cost_unknown','settled'})
            # Public model validates canonical zero/nonzero amounts and receipt ID.
            CostRecord(binding.job_id,binding.currency,binding.amount,binding.max_cost,'settled',1,
                record.timestamp,'local_settlement',actual_cost,evidence_id)
            if record.settlement_evidence_id:
                _need((record.settlement_amount,record.settlement_evidence_id) == (actual_cost,evidence_id),
                      'ONLINE_COST_SETTLEMENT_CONFLICT')
            if record.phase == 'settled':
                _need(cost.state == 'settled' and cost.actual_cost == actual_cost and cost.evidence_id == evidence_id
                      and cost.revision == record.cost_revision,'ONLINE_COST_SETTLEMENT_MISMATCH')
                return CoordinationResult('settled','ONLINE_COST_SETTLEMENT_REUSED',record,duplicate=True)
            if record.phase != 'settlement_pending':
                _need(cost.state != 'settled','ONLINE_COST_UNOWNED_SETTLEMENT')
                record = self._append(document,binding,'settlement_pending',cost=cost,
                    settlement_amount=actual_cost,settlement_evidence_id=evidence_id)
            if cost.state != 'settled':
                _need(cost.revision == record.cost_revision,'ONLINE_COST_LEDGER_REVISION_MISMATCH')
                returned = self._ledger.settle(binding.job_id,actual_cost=actual_cost,evidence_id=evidence_id,
                    expected_revision=record.cost_revision,reason='local_simulation_settlement')
                cost = self._cost(binding)
                _need(returned == cost,'ONLINE_COST_LEDGER_READBACK_MISMATCH')
            _need(cost.state == 'settled' and cost.actual_cost == actual_cost and cost.evidence_id == evidence_id
                  and cost.reason == 'local_simulation_settlement' and cost.revision == record.cost_revision+1,
                  'ONLINE_COST_SETTLEMENT_MISMATCH')
            run = self._run(binding,unknown=True)
            record = self._append(document,binding,'settled',cost=cost,run=run)
            return CoordinationResult('settled','ONLINE_COST_LOCAL_SETTLED',record)
        return self._call(binding,operation)

    def get(self,job_id):
        identifier(job_id)
        with self._lock():
            record = self._latest(self._load()).get(job_id)
            _need(record is not None,'ONLINE_COST_RECORD_NOT_FOUND')
            return record

    def submit(self):
        """No executor, callback, browser, transport or enabled dispatch path."""
        return CoordinationResult('blocked','ONLINE_COST_EXTERNAL_SUBMISSION_DISABLED')
