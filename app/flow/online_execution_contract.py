"""Pure, immutable execution CONTRACT, not a runner or an execution capability.

No store, transport, clock, BrowserPort, reservation or settlement calls. One
aggregate binds one logical job to one attempt. An authoritative durable store
must enforce unique logical/online jobs and atomic CAS consumption; calculating
a successor here is not proof it committed. Restored unconsumed snapshots never
automatically resume, because a stale snapshot cannot prove non-consumption.
"""
from dataclasses import asdict, dataclass, fields, replace
from decimal import Decimal
from enum import Enum
import hashlib
import re

from app.flow.online_approval import canonical, digest, identifier, parse_json


class ExecutionContractError(ValueError):
    pass


class ExecutionState(str, Enum):
    PREPARED = 'prepared'
    RESERVED = 'reserved'
    SUBMISSION_INTENT = 'submission_intent'
    ATTEMPT_CONSUMED = 'attempt_consumed'
    SUBMITTED_UNKNOWN = 'submitted_unknown'
    SUBMITTED_CONFIRMED = 'submitted_confirmed'
    COMPLETED = 'completed'
    COST_UNKNOWN = 'cost_unknown'
    SETTLED = 'settled'
    CANCELLED = 'cancelled'
    MANUAL_REVIEW_REQUIRED = 'manual_review_required'


_EDGES = {
    'prepared': frozenset(('reserved','cancelled')),
    'reserved': frozenset(('submission_intent','cancelled')),
    'submission_intent': frozenset(('attempt_consumed','cancelled')),
    'attempt_consumed': frozenset(('submitted_unknown','submitted_confirmed','cost_unknown')),
    'submitted_unknown': frozenset(('submitted_confirmed','cost_unknown')),
    'submitted_confirmed': frozenset(('completed','cost_unknown','settled')),
    'completed': frozenset(('cost_unknown','settled')),
    'cost_unknown': frozenset(('submitted_confirmed','completed','settled')),
    'settled': frozenset(('submitted_confirmed','completed')),
    'cancelled': frozenset(), 'manual_review_required': frozenset(),
}
_NAMESPACE = 'online_execution_contract_v1'


def _need(condition, code='EXECUTION_INVALID_DATA'):
    if not condition: raise ExecutionContractError(code)


def _money(value, *, zero=False):
    _need(type(value) is str and re.fullmatch(r'(0|[1-9][0-9]{0,11})(\.[0-9]{1,6})?',value) is not None)
    decimal = Decimal(value)
    _need(decimal > 0 or zero and decimal == 0)
    normalized = format(decimal,'f')
    if '.' in normalized: normalized = normalized.rstrip('0').rstrip('.')
    _need(normalized == value)
    return decimal


def _opaque(value):
    _need(type(value) is str and len(value) <= 512 and all(33 <= ord(c) <= 126 for c in value))


@dataclass(frozen=True)
class ExecutionBinding:
    logical_job_id: str
    online_job_id: str
    plan_id: str
    approval_id: str
    approval_revision: int
    cost_reservation_id: str
    generation_spec_hash: str
    submission_attempt_id: str
    reservation_amount: str
    approved_max_cost: str
    reservation_currency: str
    approved_currency: str

    def __post_init__(self):
        try:
            for value in (self.logical_job_id,self.online_job_id,self.approval_id,
                          self.cost_reservation_id,self.submission_attempt_id): identifier(value)
            _need(type(self.plan_id) is str and re.fullmatch(r'online_plan_[0-9a-f]{64}',self.plan_id) is not None)
            digest(self.generation_spec_hash)
            _need(type(self.approval_revision) is int and self.approval_revision > 0)
            _money(self.reservation_amount); _money(self.approved_max_cost)
            for value in (self.reservation_currency,self.approved_currency):
                _need(type(value) is str and re.fullmatch(r'[A-Z][A-Z0-9_]{0,31}',value) is not None)
        except (ValueError,TypeError,OverflowError):
            raise ExecutionContractError('EXECUTION_INVALID_BINDING') from None


@dataclass(frozen=True)
class ExecutionEvent:
    state: ExecutionState
    revision: int
    ledger_revision: int
    attempt_consumed: bool | None = False
    submission_confirmed: bool = False
    generation_completed: bool = False
    remote_request_id: str = ''
    remote_job_id: str = ''
    receipt_evidence_id: str = ''
    actual_cost: str | None = None
    reason: str = 'EXECUTION_PREPARED'

    def __post_init__(self):
        _need(type(self.state) is ExecutionState and type(self.revision) is int and 1 <= self.revision <= 64
              and type(self.ledger_revision) is int and self.ledger_revision > 0
              and (type(self.attempt_consumed) is bool or self.attempt_consumed is None)
              and type(self.submission_confirmed) is bool and type(self.generation_completed) is bool)
        _opaque(self.remote_request_id); _opaque(self.remote_job_id)
        if self.receipt_evidence_id: identifier(self.receipt_evidence_id)
        _need(type(self.receipt_evidence_id) is str and type(self.reason) is str
              and re.fullmatch(r'[A-Z0-9_]{1,128}',self.reason) is not None)
        if self.actual_cost is not None: _money(self.actual_cost,zero=True)
        if self.generation_completed: _need(self.submission_confirmed)
        if self.submission_confirmed:
            _need(self.attempt_consumed is True and bool(self.remote_request_id)
                  and bool(self.remote_job_id) and bool(self.receipt_evidence_id))
        if self.state.value in ('prepared','reserved','submission_intent','cancelled'):
            _need(self.attempt_consumed is False and not self.submission_confirmed
                  and not self.generation_completed and self.actual_cost is None
                  and not self.remote_request_id and not self.remote_job_id and not self.receipt_evidence_id)
        elif self.state is not ExecutionState.MANUAL_REVIEW_REQUIRED:
            _need(self.attempt_consumed is True)
        if self.state is ExecutionState.SUBMITTED_CONFIRMED: _need(self.submission_confirmed)
        if self.state is ExecutionState.COMPLETED: _need(self.generation_completed)
        if self.state is ExecutionState.SETTLED: _need(self.actual_cost is not None and bool(self.receipt_evidence_id))
        if self.actual_cost is not None: _need(self.attempt_consumed is True and bool(self.receipt_evidence_id))
        if self.state is ExecutionState.COST_UNKNOWN: _need(self.actual_cost is None)


def _edge(before,after):
    _need(after.revision == before.revision+1 and after.ledger_revision >= before.ledger_revision,
          'EXECUTION_STALE_REVISION')
    _need(after.state.value in _EDGES[before.state.value]
          or after.state is ExecutionState.MANUAL_REVIEW_REQUIRED
          and before.state is not ExecutionState.MANUAL_REVIEW_REQUIRED,'EXECUTION_TRANSITION_DENIED')
    if before.attempt_consumed is True: _need(after.attempt_consumed is True)
    if before.attempt_consumed is None: _need(after.attempt_consumed is None)
    if before.attempt_consumed is False and after.attempt_consumed is True:
        _need(after.state is ExecutionState.ATTEMPT_CONSUMED)
    if before.submission_confirmed: _need(after.submission_confirmed)
    if before.generation_completed: _need(after.generation_completed)
    if not before.submission_confirmed and after.submission_confirmed:
        _need(after.state is ExecutionState.SUBMITTED_CONFIRMED)
    if not before.generation_completed and after.generation_completed:
        _need(after.state is ExecutionState.COMPLETED)
    for name in ('remote_request_id','remote_job_id'):
        if getattr(before,name): _need(getattr(after,name) == getattr(before,name),'EXECUTION_REMOTE_ID_CHANGED')
    if before.actual_cost is not None: _need(after.actual_cost == before.actual_cost)
    elif after.actual_cost is not None:
        _need(after.state in (ExecutionState.SETTLED,ExecutionState.MANUAL_REVIEW_REQUIRED))
    if after.state is ExecutionState.SUBMITTED_CONFIRMED: _need(not before.submission_confirmed)
    if after.state is ExecutionState.COMPLETED:
        _need(before.submission_confirmed and not before.generation_completed)
    if after.state is ExecutionState.COST_UNKNOWN: _need(before.actual_cost is None)


@dataclass(frozen=True)
class OnlineExecutionContract:
    binding: ExecutionBinding
    events: tuple[ExecutionEvent, ...]
    recovery_required: bool = False

    def __post_init__(self):
        _need(type(self.binding) is ExecutionBinding and type(self.events) is tuple
              and 1 <= len(self.events) <= 64 and all(type(event) is ExecutionEvent for event in self.events)
              and type(self.recovery_required) is bool)
        _need(self.events[0].state is ExecutionState.PREPARED and self.events[0].revision == 1)
        for before,after in zip(self.events,self.events[1:]): _edge(before,after)
        # Never accept a rehashed history that crossed a cost gate with a mismatch.
        if any(event.state in (ExecutionState.RESERVED,ExecutionState.SUBMISSION_INTENT,
                              ExecutionState.ATTEMPT_CONSUMED) for event in self.events):
            _need(self.binding.reservation_amount == self.binding.approved_max_cost
                  and self.binding.reservation_currency == self.binding.approved_currency,'EXECUTION_COST_MISMATCH')

    @classmethod
    def prepare(cls,binding,*,ledger_revision):
        return cls(binding,(ExecutionEvent(ExecutionState.PREPARED,1,ledger_revision),))

    @property
    def state(self): return self.events[-1].state
    @property
    def revision(self): return self.events[-1].revision
    @property
    def ledger_revision(self): return self.events[-1].ledger_revision
    @property
    def attempt_consumed(self): return self.events[-1].attempt_consumed
    @property
    def generation_completed(self): return self.events[-1].generation_completed
    @property
    def remote_request_id(self): return self.events[-1].remote_request_id
    @property
    def remote_job_id(self): return self.events[-1].remote_job_id
    @property
    def receipt_evidence_id(self): return self.events[-1].receipt_evidence_id
    @property
    def actual_cost(self): return self.events[-1].actual_cost
    @property
    def reason(self): return self.events[-1].reason
    @property
    def external_submission_allowed(self): return False

    @property
    def permitted_actions(self):
        """Declarative record operations, NEVER browser/network permission."""
        if self.recovery_required: return ('reconcile_local','request_manual_review')
        common = ('inspect_local','request_manual_review')
        if self.state is ExecutionState.SUBMISSION_INTENT and self.attempt_consumed is False:
            return common+('consume_attempt',)
        if self.state in (ExecutionState.ATTEMPT_CONSUMED,ExecutionState.SUBMITTED_UNKNOWN,
                          ExecutionState.SUBMITTED_CONFIRMED,ExecutionState.COST_UNKNOWN):
            return common+('inspect_remote',)
        if self.state is ExecutionState.SETTLED and not self.generation_completed:
            return common+('inspect_remote',)
        return common

    def require_manual_review(self,reason,*,consumption_unknown=False):
        _need(type(consumption_unknown) is bool)
        if self.state is ExecutionState.MANUAL_REVIEW_REQUIRED: return self
        last = self.events[-1]
        consumed = None if consumption_unknown and last.attempt_consumed is False else last.attempt_consumed
        event = replace(last,state=ExecutionState.MANUAL_REVIEW_REQUIRED,revision=self.revision+1,
                        attempt_consumed=consumed,reason=reason)
        return OnlineExecutionContract(self.binding,self.events+(event,))

    def _scope_error(self,scope):
        if type(scope) is not ExecutionBinding: return 'EXECUTION_SCOPE_REQUIRED'
        for names,code in (
            (('approval_id','approval_revision'),'EXECUTION_APPROVAL_CHANGED'),
            (('generation_spec_hash',),'EXECUTION_SPEC_CHANGED'),
            (('cost_reservation_id','reservation_amount','approved_max_cost','reservation_currency','approved_currency'),
             'EXECUTION_COST_MISMATCH'),
            (('submission_attempt_id',),'EXECUTION_ATTEMPT_CHANGED'),
            (('logical_job_id','online_job_id','plan_id'),'EXECUTION_BINDING_CHANGED')):
            if any(getattr(scope,name) != getattr(self.binding,name) for name in names): return code
        return None

    def transition(self,state,*,expected_revision,scope,submission_attempt_id=None,ledger_revision=None,
                   remote_request_id='',remote_job_id='',receipt_evidence_id='',actual_cost=None):
        """Calculate one candidate successor. A store must atomically commit it."""
        if self.recovery_required:
            return self.require_manual_review('EXECUTION_RECONCILIATION_REQUIRED',consumption_unknown=True)
        error = self._scope_error(scope)
        if error: return self.require_manual_review(error)
        if type(expected_revision) is not int or expected_revision != self.revision:
            return self.require_manual_review('EXECUTION_STALE_REVISION')
        try: target = ExecutionState(state)
        except (ValueError,TypeError): return self.require_manual_review('EXECUTION_STATE_UNKNOWN')
        if target.value not in _EDGES[self.state.value]:
            return self.require_manual_review('EXECUTION_TRANSITION_DENIED')
        if target in (ExecutionState.RESERVED,ExecutionState.SUBMISSION_INTENT,ExecutionState.ATTEMPT_CONSUMED):
            if (scope.reservation_amount != scope.approved_max_cost
                    or scope.reservation_currency != scope.approved_currency):
                return self.require_manual_review('EXECUTION_COST_MISMATCH')
        if target is ExecutionState.ATTEMPT_CONSUMED:
            if self.attempt_consumed is not False or submission_attempt_id != self.binding.submission_attempt_id:
                return self.require_manual_review('EXECUTION_ATTEMPT_ID_MISMATCH')
        last = self.events[-1]
        for supplied,previous in ((remote_request_id,last.remote_request_id),(remote_job_id,last.remote_job_id)):
            if supplied and previous and supplied != previous:
                return self.require_manual_review('EXECUTION_REMOTE_ID_CHANGED')
        if target in (ExecutionState.SUBMITTED_CONFIRMED,ExecutionState.COMPLETED,ExecutionState.SETTLED):
            if not receipt_evidence_id: return self.require_manual_review('EXECUTION_RECEIPT_REQUIRED')
        try:
            event = replace(last,state=target,revision=self.revision+1,
                ledger_revision=self.ledger_revision if ledger_revision is None else ledger_revision,
                attempt_consumed=True if target is ExecutionState.ATTEMPT_CONSUMED else last.attempt_consumed,
                submission_confirmed=last.submission_confirmed or target is ExecutionState.SUBMITTED_CONFIRMED,
                generation_completed=last.generation_completed or target is ExecutionState.COMPLETED,
                remote_request_id=remote_request_id or last.remote_request_id,
                remote_job_id=remote_job_id or last.remote_job_id,
                receipt_evidence_id=receipt_evidence_id or last.receipt_evidence_id,
                actual_cost=actual_cost if target is ExecutionState.SETTLED else last.actual_cost,
                reason='EXECUTION_'+target.value.upper())
            return OnlineExecutionContract(self.binding,self.events+(event,))
        except (ValueError,TypeError,OverflowError):
            return self.require_manual_review('EXECUTION_CONTRADICTORY_EVIDENCE')

    def consume_attempt(self,*,expected_revision,scope,submission_attempt_id,ledger_revision=None):
        return self.transition(ExecutionState.ATTEMPT_CONSUMED,expected_revision=expected_revision,
            scope=scope,submission_attempt_id=submission_attempt_id,ledger_revision=ledger_revision)

    def recover(self):
        """No store exists here to establish that an unconsumed image is current.

        Known consumption only permits evidence/observation continuation. Unknown
        or unconsumed restored nonterminal records require manual review. A future
        authoritative CAS store is needed for safe unconsumed restart recovery.
        """
        if not self.recovery_required: return self
        if self.attempt_consumed is True or self.state in (ExecutionState.CANCELLED,ExecutionState.MANUAL_REVIEW_REQUIRED):
            return replace(self,recovery_required=False)
        return self.require_manual_review('EXECUTION_CONSUMPTION_UNVERIFIED',consumption_unknown=True)

    def to_json(self):
        payload = dict(schema_version=1,namespace=_NAMESPACE,binding=asdict(self.binding),
                       events=[asdict(event) for event in self.events])
        checksum = hashlib.sha256(canonical(payload).encode()).hexdigest()
        result = canonical({**payload,'sha256':checksum})
        _need(len(result.encode('utf-8')) <= 1048576)
        return result

    @classmethod
    def from_json(cls,raw):
        try:
            data = parse_json(raw)
            _need(type(data) is dict and set(data) == {'schema_version','namespace','binding','events','sha256'}
                  and type(data['schema_version']) is int and data['schema_version'] == 1
                  and data['namespace'] == _NAMESPACE)
            payload = {key:value for key,value in data.items() if key != 'sha256'}
            _need(data['sha256'] == hashlib.sha256(canonical(payload).encode()).hexdigest(),'EXECUTION_SNAPSHOT_CORRUPT')
            _need(type(data['binding']) is dict and set(data['binding']) == {field.name for field in fields(ExecutionBinding)}
                  and type(data['events']) is list and 1 <= len(data['events']) <= 64)
            binding = ExecutionBinding(**data['binding'])
            events = []
            for row in data['events']:
                _need(type(row) is dict and set(row) == {field.name for field in fields(ExecutionEvent)})
                events.append(ExecutionEvent(**{**row,'state':ExecutionState(row['state'])}))
            return cls(binding,tuple(events),recovery_required=True)
        except (ValueError,TypeError,KeyError,OverflowError,RecursionError):
            raise ExecutionContractError('EXECUTION_SNAPSHOT_INVALID') from None


def assert_successor(previous,candidate):
    """Pure CAS precondition, NOT a transaction/unique index/durable commit.

    The future store must supply its CURRENT authoritative previous record and
    check/commit in the same transaction; using two stale Python objects is unsafe.
    """
    _need(type(previous) is OnlineExecutionContract and type(candidate) is OnlineExecutionContract
          and not previous.recovery_required and not candidate.recovery_required
          and previous.binding == candidate.binding
          and candidate.revision == previous.revision+1
          and candidate.events[:-1] == previous.events,'EXECUTION_SUCCESSOR_CONFLICT')
