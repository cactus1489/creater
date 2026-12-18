"""Strict online approval snapshots; records are not proof of human consent."""
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from decimal import Decimal
import json
import re
from typing import ClassVar
from urllib.parse import urlsplit


class ApprovalError(ValueError):
    pass


def _check(condition):
    if not condition:
        raise ApprovalError('ONLINE_APPROVAL_INVALID')


def identifier(value):
    _check(type(value) is str and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,127}', value) is not None)
    return value


def digest(value):
    _check(type(value) is str and re.fullmatch(r'[0-9a-f]{64}', value) is not None)
    return value


def instant(value):
    try:
        _check(type(value) is str)
        result = datetime.fromisoformat(value)
        _check(result.tzinfo is not None and result.utcoffset() is not None)
        return result
    except (ValueError, TypeError, OverflowError):
        raise ApprovalError('ONLINE_APPROVAL_INVALID') from None


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _check(key not in result)
        result[key] = value
    return result


def parse_json(raw):
    try:
        _check(type(raw) is str and len(raw.encode('utf-8')) <= 1048576)
        return json.loads(raw, object_pairs_hook=_unique,
                          parse_constant=lambda _: _check(False))
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise ApprovalError('ONLINE_APPROVAL_INVALID') from None


def canonical(data):
    return json.dumps(data, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False)


@dataclass(frozen=True)
class UploadEvidence:
    sha256: str
    size_bytes: int
    kind: str

    def __post_init__(self):
        digest(self.sha256)
        _check(type(self.size_bytes) is int and self.size_bytes > 0)
        _check(type(self.kind) is str and self.kind in ('image', 'audio'))


@dataclass(frozen=True)
class OnlineApproval:
    approval_id: str
    service: str
    project_id: str
    task_key: str
    session_id: str
    revision: int
    valid_from: str
    expires_at: str
    schema_version: int = 1
    revoked: bool = False
    browser: bool = False
    network: bool = False
    login: bool = False
    prompt: bool = False
    upload: bool = False
    generation: bool = False
    download: bool = False
    origins: tuple[str, ...] = ()
    prompt_sha256: str = ''
    uploads: tuple[UploadEvidence, ...] = ()
    root_ids: tuple[str, ...] = ()
    approved_max_cost: str = ''
    approved_currency: str = ''
    generation_spec_hash: str = ''

    PERMISSIONS: ClassVar[tuple[str, ...]] = ('browser', 'network', 'login', 'prompt', 'upload', 'generation', 'download')

    def __post_init__(self):
        _check(type(self.schema_version) is int and self.schema_version in (1,2))
        if self.schema_version==1:
            _check(self.approved_max_cost==self.approved_currency==self.generation_spec_hash=='')
        else:
            digest(self.generation_spec_hash)
            value=self.approved_max_cost
            _check(type(value) is str and re.fullmatch(r'(0|[1-9][0-9]{0,11})(\.[0-9]{1,6})?',value) is not None)
            _check(Decimal(value)>0)
            normalized=format(Decimal(value),'f')
            if '.' in normalized: normalized=normalized.rstrip('0').rstrip('.')
            _check(normalized==value)
            _check(type(self.approved_currency) is str and re.fullmatch(r'[A-Z][A-Z0-9_]{0,31}',self.approved_currency) is not None)
        for name in ('approval_id', 'service', 'project_id', 'session_id'):
            identifier(getattr(self, name))
        digest(self.task_key)
        _check(type(self.revision) is int and self.revision > 0)
        _check(instant(self.valid_from) < instant(self.expires_at))
        for name in (*self.PERMISSIONS, 'revoked'):
            _check(type(getattr(self, name)) is bool)
        for value in (self.origins, self.uploads, self.root_ids):
            _check(type(value) is tuple)
        _check(all(type(x) is str for x in self.origins + self.root_ids))
        _check(all(type(x) is UploadEvidence for x in self.uploads))
        for value in (self.origins, self.uploads, self.root_ids):
            _check(len(value) == len(set(value)))
        for origin in self.origins:
            try:
                parsed = urlsplit(origin)
                _check(parsed.scheme == 'https' and bool(parsed.hostname) and not parsed.username
                       and not parsed.password and not parsed.path and not parsed.query and not parsed.fragment
                       and origin == 'https://' + parsed.netloc and not any(c.isspace() for c in origin)
                       and '\\' not in origin)
                parsed.port
            except ValueError:
                raise ApprovalError('ONLINE_APPROVAL_INVALID') from None
        for root in self.root_ids:
            identifier(root)
        _check(type(self.prompt_sha256) is str)
        if self.prompt_sha256:
            digest(self.prompt_sha256)
        _check(len(self.to_json().encode('utf-8')) <= 1048576)

    def to_dict(self):
        data = asdict(self)
        if self.schema_version==1:
            for name in ('approved_max_cost','approved_currency','generation_spec_hash'): data.pop(name)
        for name in ('origins', 'uploads', 'root_ids'):
            data[name] = list(data[name])
        return data

    def to_json(self):
        return canonical(self.to_dict())

    @classmethod
    def from_dict(cls, data):
        try:
            _check(type(data) is dict)
            expected={f.name for f in fields(cls)}
            if data.get('schema_version')==1:
                expected-= {'approved_max_cost','approved_currency','generation_spec_hash'}
            _check(set(data)==expected)
            values = dict(data)
            for name in ('origins', 'uploads', 'root_ids'):
                _check(type(values[name]) is list)
                values[name] = tuple(values[name])
            items = []
            for item in values['uploads']:
                _check(type(item) is dict and set(item) == {'sha256', 'size_bytes', 'kind'})
                items.append(UploadEvidence(**item))
            values['uploads'] = tuple(items)
            return cls(**values)
        except (TypeError, ValueError, KeyError, RecursionError):
            raise ApprovalError('ONLINE_APPROVAL_INVALID') from None

    @classmethod
    def from_json(cls, raw):
        return cls.from_dict(parse_json(raw))
