"""Local cost reservations, not consent, pricing, payment or an execution permit.

One explicitly supplied directory owns one currency and lifetime shared budget.
All readers/writers use the same native lock. Unknown charges stay reserved.
Snapshots form an integrity chain; this does not authenticate billing evidence,
protect against privileged rewriting/rollback, or atomically submit remotely.
No Runner/Policy wiring: real generation remains blocked.
"""
from dataclasses import asdict, dataclass, fields, replace
from datetime import datetime, timezone
from decimal import Context, Decimal, localcontext
import hashlib
import os
from pathlib import Path
import re
import stat
import tempfile

from app.flow.online_approval import canonical, identifier, parse_json
from app.flow.state_store import file_lock, StoreBusy
from app.flow.online_execution_barrier import guarded_writer, store_guard, require_writer, inner_lock_scope, validate_store, validate_append_only


class LedgerError(ValueError):
    """Invalid input, damaged storage, or uncertain local commit; safe code only."""


class LedgerBusy(LedgerError):
    """Native contention only; caller may retry this local operation."""


class LedgerConflict(LedgerError):
    """Identity, revision, immutable configuration or transition conflict."""


class LimitExceeded(LedgerError):
    pass


_MAX_BYTES = 1048576
_EDGES = {
    'reserved': {'submission_unknown', 'cost_unknown', 'released'},
    'submission_unknown': {'cost_unknown', 'settled'},
    'cost_unknown': {'settled'},
    'released': set(), 'settled': set(),
}


def _need(condition, code='COST_LEDGER_INVALID_INPUT'):
    if not condition:
        raise LedgerError(code)


def _amount(value, *, zero=False):
    _need(type(value) is str and re.fullmatch(r'(0|[1-9][0-9]{0,11})(\.[0-9]{1,6})?', value) is not None)
    amount = Decimal(value)
    _need(amount > 0 or (zero and amount == 0))
    return format(amount, 'f').rstrip('0').rstrip('.') if '.' in value else value


def _reason(value):
    _need(type(value) is str and 1 <= len(value) <= 256 and bool(value.strip())
          and all(ord(c) >= 32 for c in value))
    return value


def _instant(value):
    _need(type(value) is str)
    try:
        result = datetime.fromisoformat(value)
        _need(result.tzinfo is not None and result.utcoffset() is not None)
        return result
    except (ValueError, TypeError, OverflowError):
        raise LedgerError('COST_LEDGER_INVALID_TIME') from None


@dataclass(frozen=True)
class CostRecord:
    job_id: str
    currency: str
    reserved_amount: str
    max_cost: str
    state: str
    revision: int
    timestamp: str
    reason: str
    actual_cost: str | None = None
    evidence_id: str = ''

    def __post_init__(self):
        try:
            identifier(self.job_id)
            _need(type(self.currency) is str and re.fullmatch(r'[A-Z][A-Z0-9_]{0,31}', self.currency) is not None)
            _need(_amount(self.reserved_amount) == self.reserved_amount
                  and _amount(self.max_cost) == self.max_cost
                  and Decimal(self.reserved_amount) <= Decimal(self.max_cost))
            _need(type(self.state) is str and self.state in _EDGES
                  and type(self.revision) is int and self.revision > 0)
            _instant(self.timestamp); _reason(self.reason)
            if self.state == 'settled':
                _need(_amount(self.actual_cost, zero=True) == self.actual_cost)
                identifier(self.evidence_id)
            else:
                _need(self.actual_cost is None and self.evidence_id == '')
        except (ValueError, TypeError, OverflowError):
            raise LedgerError('COST_LEDGER_INVALID_RECORD') from None

    @property
    def overrun(self):
        return self.actual_cost is not None and Decimal(self.actual_cost) > Decimal(self.reserved_amount)


@dataclass(frozen=True)
class CostBalance:
    currency: str
    total_limit: str
    reserved: str
    spent: str
    available: str
    overrun: str


def _text(amount):
    result = format(amount, 'f')
    return result.rstrip('0').rstrip('.') if '.' in result else result


class CostLedger:
    def __init__(self, directory, *, currency, total_limit, clock=None, create=False):
        try:
            _need(type(currency) is str and re.fullmatch(r'[A-Z][A-Z0-9_]{0,31}', currency) is not None)
            self.currency, self.total_limit = currency, _amount(total_limit)
            _need((clock is None or callable(clock)) and type(create) is bool)
            self._initializing = create
            self._clock = clock if clock is not None else lambda:datetime.now(timezone.utc)
            self.directory = Path(directory)
            self.path = self.directory/'cost_ledger.json'
            self.lock_path = self.directory/'cost_ledger.lock'
            self._paths()
            def initialize(document):
                if not self.path.exists():
                    self._write(document)
            with store_guard(self.directory,'ledger',LedgerError,LedgerBusy):
                self._transaction(initialize)
            self._initializing = False
        except LedgerError:
            raise
        except (OSError, ValueError, TypeError):
            raise LedgerError('COST_LEDGER_SETUP_FAILED') from None

    def _config(self):
        return dict(schema_version=1, currency=self.currency, total_limit=self.total_limit)

    def _paths(self):
        root = self.directory
        _need(root.is_absolute() and '..' not in root.parts and root != Path(root.anchor)
              and not str(root).startswith(('\\\\', '//')) and root.is_dir()
              and not any(':' in part for part in root.parts[1:]), 'COST_LEDGER_PATH_INVALID')
        if os.name == 'nt':
            import ctypes
            _need(ctypes.windll.kernel32.GetDriveTypeW(str(root.anchor)) == 3, 'COST_LEDGER_PATH_INVALID')
        for target in (self.path, self.lock_path):
            for part in (*reversed(target.parents), target):
                try: info = part.lstat()
                except FileNotFoundError: continue
                _need(not stat.S_ISLNK(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & 0x400,
                      'COST_LEDGER_PATH_INVALID')
                if part == target:
                    _need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'COST_LEDGER_PATH_INVALID')
        _need(root.resolve() == root, 'COST_LEDGER_PATH_INVALID')

    def _read(self):
        if not self.path.exists():
            _need(self._initializing, 'COST_LEDGER_NOT_FOUND')
            return {**self._config(), 'events': []}
        with self.path.open('rb') as stream:
            raw = stream.read(_MAX_BYTES+1)
        _need(len(raw) <= _MAX_BYTES, 'COST_LEDGER_CORRUPT')
        document = parse_json(raw.decode('utf-8'))
        _need(type(document) is dict and set(document) == {'schema_version','currency','total_limit','events'}
              and type(document['schema_version']) is int and document['schema_version'] == 1
              and type(document['events']) is list, 'COST_LEDGER_CORRUPT')
        if {key:document[key] for key in self._config()} != self._config():
            raise LedgerConflict('COST_LEDGER_CONFIG_CONFLICT')
        previous = hashlib.sha256(canonical(self._config()).encode()).hexdigest()
        latest, receipts, last_time = {}, set(), None
        for event in document['events']:
            _need(type(event) is dict and set(event) == {'record','previous_sha256','sha256'}, 'COST_LEDGER_CORRUPT')
            values = event['record']
            _need(type(values) is dict and set(values) == {field.name for field in fields(CostRecord)},
                  'COST_LEDGER_CORRUPT')
            record = CostRecord(**values)
            _need(record.currency == self.currency, 'COST_LEDGER_CORRUPT')
            payload = dict(record=values, previous_sha256=previous)
            checksum = hashlib.sha256(canonical(payload).encode()).hexdigest()
            _need(event['previous_sha256'] == previous and event['sha256'] == checksum, 'COST_LEDGER_CORRUPT')
            prior = latest.get(record.job_id)
            if prior is None:
                _need(record.state == 'reserved' and record.revision == 1, 'COST_LEDGER_CORRUPT')
                held = sum((self._held(row) for row in latest.values()), Decimal(0))
                _need(held + Decimal(record.reserved_amount) <= Decimal(self.total_limit), 'COST_LEDGER_CORRUPT')
            else:
                _need(record.state in _EDGES[prior.state] and record.revision == prior.revision+1
                      and replace(prior, state=record.state, revision=record.revision, timestamp=record.timestamp,
                                  reason=record.reason, actual_cost=record.actual_cost, evidence_id=record.evidence_id) == record,
                      'COST_LEDGER_CORRUPT')
            when = _instant(record.timestamp)
            _need(last_time is None or when >= last_time, 'COST_LEDGER_CORRUPT')
            if record.state == 'settled':
                _need(record.evidence_id not in receipts, 'COST_LEDGER_CORRUPT')
                receipts.add(record.evidence_id)
            latest[record.job_id], previous, last_time = record, checksum, when
        return document

    def _write(self, document):
        validate_store(self,'ledger',LedgerError)
        require_writer(self.directory,'ledger',LedgerError)
        if self.path.exists(): validate_append_only(self._read(),document,LedgerError)
        raw = canonical(document).encode('utf-8')
        _need(len(raw) <= _MAX_BYTES, 'COST_LEDGER_FULL')
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.directory, prefix='.cost-', suffix='.tmp', delete=False) as stream:
                temporary = Path(stream.name)
                if stream.write(raw) != len(raw): raise OSError('short write')
                stream.flush(); os.fsync(stream.fileno())
            self._paths()
            os.replace(temporary, self.path)
            _need(self._read() == document, 'COST_LEDGER_READBACK_FAILED')
        finally:
            if temporary is not None and temporary.exists(): temporary.unlink()

    def _transaction(self, callback):
        try:
            self._paths()
            with self.lock_path.open('a+b', buffering=0): pass
            self._paths()
            with file_lock(self.lock_path, root=self.directory), inner_lock_scope():
                self._paths()
                # Do not inherit display/rounding settings from caller threads.
                # 40 digits exceed the bound implied by 1MiB of 18-digit costs.
                with localcontext(Context(prec=40)):
                    return callback(self._read())
        except StoreBusy:
            raise LedgerBusy('COST_LEDGER_BUSY') from None
        except LedgerError:
            raise
        except (OSError, ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
            # Replacement may already have committed. Read/retry the exact same
            # operation; this exception must never trigger remote resubmission.
            raise LedgerError('COST_LEDGER_IO_OR_DATA_ERROR') from None

    @staticmethod
    def _latest(document):
        return {row['record']['job_id']:CostRecord(**row['record']) for row in document['events']}

    @staticmethod
    def _held(record):
        if record.state == 'settled': return Decimal(record.actual_cost)
        if record.state == 'released': return Decimal(0)
        return Decimal(record.reserved_amount)

    def _append(self, document, record, *, reserve_capacity=False):
        events = document['events']
        previous = events[-1]['sha256'] if events else hashlib.sha256(canonical(self._config()).encode()).hexdigest()
        if events:
            _need(_instant(record.timestamp) >= _instant(events[-1]['record']['timestamp']), 'COST_LEDGER_CLOCK_INVALID')
        payload = dict(record=asdict(record), previous_sha256=previous)
        events.append({**payload, 'sha256':hashlib.sha256(canonical(payload).encode()).hexdigest()})
        if reserve_capacity:
            self._check_capacity(document)
        self._write(document)
        return record

    def _check_capacity(self, document):
        # Admission must leave room for ALL already-held jobs to become
        # submitted, uncertain and settled, even with maximum-size evidence.
        # Otherwise a bounded journal could strand a real charge forever.
        future = 0
        for record in self._latest(document).values():
            remaining = {'reserved':3, 'submission_unknown':2, 'cost_unknown':1}.get(record.state, 0)
            if remaining:
                largest = {**asdict(record), 'state':'submission_unknown', 'revision':4,
                    'timestamp':'9999-12-31T23:59:59.999999+00:00', 'reason':'\U0010ffff'*256,
                    'actual_cost':'999999999999.999999', 'evidence_id':'x'*128}
                # This is a size upper bound, not a valid persisted state.
                event = dict(record=largest, previous_sha256='0'*64, sha256='0'*64)
                future += remaining * (len(canonical(event).encode('utf-8'))+1)
        _need(len(canonical(document).encode('utf-8'))+future <= _MAX_BYTES,
              'COST_LEDGER_CAPACITY_REQUIRED')

    def _now(self):
        try:
            value = self._clock()
            _need(type(value) is datetime and value.tzinfo is not None and value.utcoffset() is not None)
            return value.astimezone(timezone.utc).isoformat()
        except Exception:
            raise LedgerError('COST_LEDGER_CLOCK_INVALID') from None

    def get(self, job_id):
        return self._transaction(lambda document:self._get(document, job_id))

    @staticmethod
    def _get(document, job_id):
        identifier(job_id)
        record = CostLedger._latest(document).get(job_id)
        _need(record is not None, 'COST_LEDGER_JOB_NOT_FOUND')
        return record

    def history(self, job_id):
        def read(document):
            self._get(document, job_id)
            return tuple(CostRecord(**row['record']) for row in document['events'] if row['record']['job_id'] == job_id)
        return self._transaction(read)

    def balance(self):
        def read(document):
            rows = self._latest(document).values()
            reserved = sum((Decimal(row.reserved_amount) for row in rows
                            if row.state not in ('settled', 'released')), Decimal(0))
            spent = sum((Decimal(row.actual_cost) for row in rows if row.state == 'settled'), Decimal(0))
            difference = Decimal(self.total_limit)-reserved-spent
            return CostBalance(self.currency, self.total_limit, _text(reserved), _text(spent),
                               _text(max(difference, Decimal(0))), _text(max(-difference, Decimal(0))))
        return self._transaction(read)

    @guarded_writer('ledger',LedgerError,LedgerBusy)
    def reserve(self, job_id, *, amount, max_cost, reason):
        def reserve(document):
            identifier(job_id)
            value, cap = _amount(amount), _amount(max_cost)
            _reason(reason)
            rows = self._latest(document)
            if job_id in rows:
                first = next(row['record'] for row in document['events'] if row['record']['job_id'] == job_id)
                if (first['reserved_amount'], first['max_cost'], first['reason']) != (value, cap, reason):
                    raise LedgerConflict('COST_LEDGER_RESERVATION_CONFLICT')
                return rows[job_id]  # Never reserve a released/settled job again.
            used = sum((self._held(row) for row in rows.values()), Decimal(0))
            if Decimal(value) > Decimal(cap) or used+Decimal(value) > Decimal(self.total_limit):
                raise LimitExceeded('COST_LEDGER_LIMIT_EXCEEDED')
            return self._append(document, CostRecord(job_id, self.currency, value, cap, 'reserved', 1, self._now(), reason),
                                reserve_capacity=True)
        return self._transaction(reserve)

    def _move(self, job_id, state, *, expected_revision, reason, actual_cost=None, evidence_id=''):
        def move(document):
            _need(type(expected_revision) is int and expected_revision > 0)
            _reason(reason)
            current = self._get(document, job_id)
            amount = _amount(actual_cost, zero=True) if state == 'settled' else None
            if state == 'settled': identifier(evidence_id)
            if (current.state, current.reason, current.actual_cost, current.evidence_id) == (state, reason, amount, evidence_id):
                return current  # Lost acknowledgement: same operation, no new event.
            if current.revision != expected_revision:
                raise LedgerConflict('COST_LEDGER_REVISION_CONFLICT')
            if state not in _EDGES[current.state]:
                raise LedgerConflict('COST_LEDGER_TRANSITION_DENIED')
            if evidence_id and any(row.evidence_id == evidence_id for row in self._latest(document).values()):
                raise LedgerConflict('COST_LEDGER_EVIDENCE_CONFLICT')
            updated = replace(current, state=state, revision=current.revision+1,
                              timestamp=self._now(), reason=reason, actual_cost=amount, evidence_id=evidence_id)
            return self._append(document, updated)
        return self._transaction(move)

    @guarded_writer('ledger',LedgerError,LedgerBusy)
    def mark_submitted(self, job_id, *, expected_revision, reason):
        """Persist intent BEFORE a future single dispatch; not proof of delivery."""
        return self._move(job_id, 'submission_unknown', expected_revision=expected_revision, reason=reason)

    @guarded_writer('ledger',LedgerError,LedgerBusy)
    def mark_uncertain(self, job_id, *, expected_revision, reason):
        return self._move(job_id, 'cost_unknown', expected_revision=expected_revision, reason=reason)

    @guarded_writer('ledger',LedgerError,LedgerBusy)
    def release(self, job_id, *, expected_revision, reason):
        """Cancellation before submission only. Submitted zero charge needs evidence."""
        return self._move(job_id, 'released', expected_revision=expected_revision, reason=reason)

    @guarded_writer('ledger',LedgerError,LedgerBusy)
    def settle(self, job_id, *, actual_cost, evidence_id, expected_revision, reason):
        """Caller supplies verified billing evidence; zero is a confirmed no-charge.

        Actual overruns remain recorded, never hidden to make a budget look safe.
        No service verification, refund, payment or implicit reservation occurs.
        """
        return self._move(job_id, 'settled', actual_cost=actual_cost, evidence_id=evidence_id,
                          expected_revision=expected_revision, reason=reason)
