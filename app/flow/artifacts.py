"""Versioned artifact descriptions, independent of adapters and storage roots.

Kinds describe provenance: a PNG fixture is never promoted to a real image.
Verification is caller-supplied evidence, not an assertion of media decoding.
"""

from collections.abc import Mapping
from dataclasses import dataclass, fields
import json
import math
import re
from types import MappingProxyType


class ArtifactError(ValueError):
    """Invalid or unsupported artifact description."""


MAX_DOCUMENT_BYTES = 1024 * 1024
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z')
_SHA256 = re.compile(r'[a-f0-9]{64}\Z')
_MEDIA = {
    'fake_metadata': frozenset({'application/json'}),
    'synthetic_fixture': frozenset({'image/png', 'image/jpeg', 'image/webp', 'video/mp4', 'video/webm'}),
    'image': frozenset({'image/png', 'image/jpeg', 'image/webp'}),
    'video': frozenset({'video/mp4', 'video/webm'}),
}
_RESERVED = frozenset({'CON', 'PRN', 'AUX', 'NUL', 'CONIN$', 'CONOUT$',
                       *(f'COM{i}' for i in '123456789¹²³'),
                       *(f'LPT{i}' for i in '123456789¹²³')})


def identifier(value):
    if not isinstance(value, str) or not _ID.fullmatch(value) or value in {'.', '..'}:
        raise ArtifactError('INVALID_ARTIFACT_IDENTIFIER')
    return value


def relative_path(value):
    """Portable POSIX relative spelling; reject Windows aliases and ADS too."""
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise ArtifactError('INVALID_ARTIFACT_PATH')
    for part in value.split('/'):
        if (not part or part in {'.', '..'} or part.endswith(('.', ' '))
                or any(ord(c) < 32 or ord(c) == 127 or c in '\\:*?"<>|' for c in part)
                or part.split('.')[0].rstrip(' ').upper() in _RESERVED):
            raise ArtifactError('INVALID_ARTIFACT_PATH')
    if value.split('/')[0].casefold() == '.artifacts':
        raise ArtifactError('RESERVED_ARTIFACT_PATH')
    try:
        value.encode('utf-8')
    except UnicodeError as error:
        raise ArtifactError('INVALID_ARTIFACT_PATH') from error
    return value


def _freeze(value, depth=0):
    if depth > 16:
        raise ArtifactError('ARTIFACT_METADATA_TOO_DEEP')
    if value is None or type(value) in (bool, int, str):
        if isinstance(value, str):
            try: value.encode('utf-8')
            except UnicodeError as error: raise ArtifactError('INVALID_METADATA_TEXT') from error
        return value
    if type(value) is float and math.isfinite(value):
        return value
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise ArtifactError('METADATA_KEYS_MUST_BE_STRINGS')
        return MappingProxyType({key: _freeze(item, depth + 1) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze(item, depth + 1) for item in value)
    raise ArtifactError('METADATA_MUST_BE_FINITE_JSON')


def _thaw(value):
    if isinstance(value, Mapping): return {key: _thaw(item) for key, item in value.items()}
    if isinstance(value, tuple): return [_thaw(item) for item in value]
    return value


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result: raise ArtifactError('DUPLICATE_JSON_FIELD')
        result[key] = value
    return result


@dataclass(frozen=True)
class Artifact:
    schema_version: int
    artifact_id: str
    asset_id: str
    operation_key: str
    producer: str
    kind: str
    root_id: str
    relative_path: str
    sha256: str
    size_bytes: int
    media_type: str
    metadata: Mapping | None = None
    verification: Mapping | None = None

    def __post_init__(self):
        if type(self.schema_version) is not int or self.schema_version != 1:
            raise ArtifactError('UNSUPPORTED_ARTIFACT_SCHEMA')
        for name in ('artifact_id', 'asset_id', 'operation_key', 'producer', 'root_id'):
            identifier(getattr(self, name))
        relative_path(self.relative_path)
        if not isinstance(self.kind, str) or self.kind not in _MEDIA:
            raise ArtifactError('INVALID_ARTIFACT_KIND')
        if not isinstance(self.media_type, str) or self.media_type not in _MEDIA[self.kind]:
            raise ArtifactError('INVALID_KIND_MEDIA_TYPE')
        if not isinstance(self.sha256, str) or not _SHA256.fullmatch(self.sha256):
            raise ArtifactError('INVALID_ARTIFACT_SHA256')
        if type(self.size_bytes) is not int or not 0 <= self.size_bytes <= 2**63 - 1:
            raise ArtifactError('INVALID_ARTIFACT_SIZE')
        for name in ('metadata', 'verification'):
            value = getattr(self, name)
            if value is not None and not isinstance(value, Mapping):
                raise ArtifactError('ARTIFACT_METADATA_REQUIRES_OBJECT')
            object.__setattr__(self, name, _freeze({} if value is None else value))
        self.to_json()  # Bound the complete document, including caller metadata.

    def to_dict(self):
        return {field.name: _thaw(getattr(self, field.name)) for field in fields(self)}

    def to_json(self):
        try:
            raw = json.dumps(self.to_dict(), ensure_ascii=False, allow_nan=False,
                             sort_keys=True, separators=(',', ':')) + '\n'
            if len(raw.encode('utf-8')) > MAX_DOCUMENT_BYTES:
                raise ArtifactError('ARTIFACT_DOCUMENT_TOO_LARGE')
            return raw
        except (ValueError, TypeError, UnicodeError, OverflowError, RecursionError) as error:
            if isinstance(error, ArtifactError): raise
            raise ArtifactError('INVALID_ARTIFACT_JSON') from error

    @classmethod
    def from_dict(cls, data):
        names = {field.name for field in fields(cls)}
        required = names - {'metadata', 'verification'}
        if (not isinstance(data, dict) or not required <= data.keys()
                or not data.keys() <= names):
            raise ArtifactError('INVALID_ARTIFACT_FIELDS')
        return cls(**data)

    @classmethod
    def from_json(cls, document):
        try:
            if not isinstance(document, (str, bytes)):
                raise ArtifactError('INVALID_ARTIFACT_JSON')
            raw = document.encode('utf-8') if isinstance(document, str) else document
            if len(raw) > MAX_DOCUMENT_BYTES: raise ArtifactError('ARTIFACT_DOCUMENT_TOO_LARGE')
            data = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_pairs,
                              parse_constant=lambda _: (_ for _ in ()).throw(ArtifactError('NONFINITE_JSON')))
            return cls.from_dict(data)
        except (ValueError, TypeError, UnicodeError, RecursionError) as error:
            if isinstance(error, ArtifactError): raise
            raise ArtifactError('INVALID_ARTIFACT_JSON') from error
