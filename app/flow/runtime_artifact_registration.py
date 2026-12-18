"""One fixed local Runtime capture per job, followed by recoverable registration.

The companion receipt binds to the exact prepared OnlineRunRecord. Its registered
state means local fixture registration only; it never advances the online run.
An interrupted capture is unknown, never automatically repeated. A known capture
can be registered again without a Port, browser, approval grant or new capture.
Receipts detect corruption, not hostile rewriting by a privileged local writer.
"""
import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import stat
import struct
import tempfile
import zlib

from app.flow.artifact_store import ArtifactStore, ArtifactStoreError, ArtifactConflict
from app.flow.artifacts import Artifact, ArtifactError
from app.flow.online_approval import canonical, identifier, parse_json
from app.flow.online_browser_port import OnlineBrowserPort, OnlinePortResult
from app.flow.online_run_store import OnlineRunRecord, OnlineRunStore, RunStoreError
from app.flow.playwright_runtime import LocalFixtureEvidence, FIXTURE_HTML, FIXTURE_TITLE, FIXTURE_TEXT, _path
from app.flow.state_store import StoreBusy, file_lock


@dataclass(frozen=True)
class RuntimeArtifactResult:
    ok: bool
    code: str
    status: str
    artifact: Artifact | None = None
    artifact_registered: bool = False
    run_linked: bool = False
    retryable: bool = False
    capture_result: OnlinePortResult | None = None


class _Rejected(RuntimeError):
    pass


def _need(condition, code='RUNTIME_ARTIFACT_INVALID_EVIDENCE'):
    if not condition:
        raise _Rejected(code)


def _png_metadata(data):
    """Bounded static 8-bit RGB/RGBA PNG: CRC, zlib stream and scanline shape."""
    _need(type(data) is bytes and 45 <= len(data) <= 4*1024*1024
          and data[:8] == b'\x89PNG\r\n\x1a\n')
    offset, header, chunks, ended, after_idat = 8, None, [], False, False
    while offset < len(data):
        _need(offset+12 <= len(data))
        length, kind = struct.unpack('>I4s', data[offset:offset+8])
        end = offset+12+length
        _need(end <= len(data) and all(65 <= c <= 90 or 97 <= c <= 122 for c in kind)
              and not kind[2] & 32)
        payload = data[offset+8:offset+8+length]
        crc = struct.unpack('>I', data[end-4:end])[0]
        _need(zlib.crc32(kind+payload) & 0xffffffff == crc)
        if header is None:
            _need(kind == b'IHDR' and length == 13)
            header = struct.unpack('>IIBBBBB', payload)
            width, height, bits, color, compression, filtering, interlace = header
            _need((width, height) == (360, 640) and bits == 8 and color in (2, 6)
                  and compression == filtering == interlace == 0)
        elif kind == b'IDAT':
            _need(not after_idat)
            chunks.append(payload)
        elif kind == b'IEND':
            _need(length == 0 and chunks and end == len(data))
            ended = True
            break
        else:
            _need(kind not in (b'IHDR', b'acTL', b'fcTL', b'fdAT') and bool(kind[0] & 32))
            after_idat = bool(chunks)
        offset = end
    _need(ended)
    step = width*(3 if color == 2 else 4)+1
    decoder = zlib.decompressobj()
    raw = decoder.decompress(b''.join(chunks), step*height+1)
    _need(decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail
          and len(raw) == step*height and all(raw[i] <= 4 for i in range(0, len(raw), step)))
    return dict(width=width, height=height, bit_depth=bits, color_type=color)


def _record(store, job_id):
    record = store.get(job_id)
    _need(type(record) is OnlineRunRecord and record.job_id == job_id
          and record.state == 'prepared' and record.revision == 1,
          'RUNTIME_ARTIFACT_RECORD_MISMATCH')
    return record


def _write_receipt(path, receipt):
    _path(path)
    payload = {**receipt, 'sha256': hashlib.sha256(canonical(receipt).encode()).hexdigest()}
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            raw = canonical(payload).encode()
            if stream.write(raw) != len(raw):
                raise OSError('short write')
            stream.flush()
            os.fsync(stream.fileno())
        _path(path)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _read_receipt(path, binding):
    _path(path)
    with path.open('rb') as stream:
        raw = stream.read(1024*1024+1)
    _need(len(raw) <= 1024*1024, 'RUNTIME_ARTIFACT_RECEIPT_INVALID')
    receipt = parse_json(raw.decode('utf-8'))
    _need(type(receipt) is dict and set(receipt) == {*binding, 'state', 'artifact', 'sha256'},
          'RUNTIME_ARTIFACT_RECEIPT_INVALID')
    _need(type(receipt['schema_version']) is int and receipt['schema_version'] == 1
          and OnlineRunRecord.from_dict(receipt['record']) == OnlineRunRecord.from_dict(binding['record']),
          'RUNTIME_ARTIFACT_RECEIPT_INVALID')
    digest = receipt.pop('sha256')
    _need(digest == hashlib.sha256(canonical(receipt).encode()).hexdigest()
          and all(receipt[k] == value for k, value in binding.items()),
          'RUNTIME_ARTIFACT_RECEIPT_INVALID')
    _need(receipt['state'] in ('capture_pending', 'registration_pending', 'registered'),
          'RUNTIME_ARTIFACT_RECEIPT_INVALID')
    _need((receipt['artifact'] is None) == (receipt['state'] == 'capture_pending'),
          'RUNTIME_ARTIFACT_RECEIPT_INVALID')
    return receipt


def _read_png(store, root_id, relative):
    path = store.resolve(root_id, relative)
    _need(path.suffix.lower() == '.png')
    with path.open('rb') as stream:
        before = os.fstat(stream.fileno())
        _need(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and before.st_size <= 4*1024*1024)
        data = stream.read(4*1024*1024+1)
        after = path.stat()
        _need((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_nlink)
              == (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_nlink))
    store.resolve(root_id, relative)
    return data, _png_metadata(data)


def _artifact(record, root_id, root, relative, data, metadata):
    identity = canonical([1, record.to_dict(), root_id, os.path.normcase(str(root)), relative])
    suffix = hashlib.sha256(identity.encode()).hexdigest()
    return Artifact(1, 'runtime_artifact_'+suffix, 'runtime_asset_'+suffix,
        'runtime_capture_'+suffix, 'local_playwright_runtime', 'synthetic_fixture', root_id,
        relative, hashlib.sha256(data).hexdigest(), len(data), 'image/png',
        metadata={**metadata, 'capture_backend': 'playwright_chromium', 'source': 'fixed_local_html',
                  'fixture_html_sha256': hashlib.sha256(FIXTURE_HTML.encode()).hexdigest()},
        verification={'checks': ['sha256', 'size', 'png_chunk_crc', 'png_scanlines', 'run_record_binding'],
                      'offline': True, 'external_service_result': False, 'runtime_capture': True})


def capture_and_register_runtime_fixture(*, run_store, job_id, artifact_store, root_id, port=None):
    """Capture once through an approved active Port, or resume known-file registration.

The registration coordinator lock is separate from Port's Job/Session locks.
Never hold job_lock while calling the Port, which acquires it for authorization.
No auto start/close, network, capture retry, run transition or adapter invocation.
"""
    artifact, capture = None, None
    state, published, linked = 'not_started', False, False
    try:
        _need(type(run_store) is OnlineRunStore and type(artifact_store) is ArtifactStore,
              'RUNTIME_ARTIFACT_INVALID_INPUT')
        identifier(job_id)
        root = artifact_store.resolve(root_id, 'runtime_registration_probe.png').parent
        with run_store.job_lock(job_id):
            initial = _record(run_store, job_id)
        receipts = _path(run_store.directory/'runtime_artifacts')
        receipts.mkdir(exist_ok=True)
        _path(receipts)
        key = hashlib.sha256(job_id.encode()).hexdigest()
        path = receipts/(key+'.json')
        lock = _path(run_store.directory/'locks'/('runtime_artifact_'+key+'.lock'))
        with lock.open('a+b', buffering=0):
            pass
        with file_lock(lock, root=run_store.directory):
            with run_store.job_lock(job_id):
                _need(_record(run_store, job_id) == initial, 'RUNTIME_ARTIFACT_RECORD_MISMATCH')
                binding = dict(schema_version=1, record=initial.to_dict(), root_id=root_id,
                               root_path=os.path.normcase(str(root)))
                if path.exists():
                    receipt = _read_receipt(path, binding)
                    state = receipt['state']
                    _need(state != 'capture_pending', 'RUNTIME_ARTIFACT_CAPTURE_UNKNOWN')
                else:
                    _need(type(port) is OnlineBrowserPort
                          and port.matches_run_record(initial, run_store=run_store, require_active_local=True),
                          'RUNTIME_ARTIFACT_PORT_MISMATCH')
                    receipt = {**binding, 'state': 'capture_pending', 'artifact': None}
                    _write_receipt(path, receipt)  # Before any possible capture.
                    state = 'capture_pending'
            if receipt['artifact'] is None:
                capture = port.check_local_fixture()  # Preflight + Port Job Lock remain mandatory.
                _need(type(capture) is OnlinePortResult and capture.ok and capture.executed
                      and not capture.simulated_only and type(capture.local_evidence) is LocalFixtureEvidence)
                evidence = capture.local_evidence
                _need(evidence.title == FIXTURE_TITLE and evidence.text == FIXTURE_TEXT
                      and type(evidence.size_bytes) is int and type(evidence.width) is int
                      and type(evidence.height) is int and (evidence.width, evidence.height) == (360, 640))
                source = Path(evidence.screenshot_path)
                _need(source.is_absolute() and '..' not in source.parts
                      and not str(source).startswith(('\\\\', '//')))
                relative = os.path.normcase(source.relative_to(root).as_posix()).replace('\\', '/')
                _need(artifact_store.resolve(root_id, relative) == source)
                data, metadata = _read_png(artifact_store, root_id, relative)
                _need(len(data) == evidence.size_bytes and hashlib.sha256(data).hexdigest() == evidence.sha256)
                artifact = _artifact(initial, root_id, root, relative, data, metadata)
                receipt = {**binding, 'state': 'registration_pending', 'artifact': artifact.to_dict()}
                with run_store.job_lock(job_id):
                    _need(_record(run_store, job_id) == initial, 'RUNTIME_ARTIFACT_RECORD_MISMATCH')
                    _write_receipt(path, receipt)  # Known immutable evidence BEFORE publication.
                state = 'registration_pending'
            else:
                artifact = Artifact.from_dict(receipt['artifact'])
                data, metadata = _read_png(artifact_store, root_id, artifact.relative_path)
                _need(artifact == _artifact(initial, root_id, root, artifact.relative_path, data, metadata))
            artifact_store.publish(artifact, data)
            _need(artifact_store.load(root_id, artifact.relative_path) == artifact)
            published = True
            with run_store.job_lock(job_id):
                _need(_record(run_store, job_id) == initial, 'RUNTIME_ARTIFACT_RECORD_MISMATCH')
                if state != 'registered':
                    receipt = {**receipt, 'state': 'registered'}
                    try:
                        _write_receipt(path, receipt)
                    except OSError:
                        return RuntimeArtifactResult(False, 'RUNTIME_ARTIFACT_LINK_PENDING',
                            'registration_pending', artifact, True, False, True, capture)
                _need(_read_receipt(path, binding) == receipt, 'RUNTIME_ARTIFACT_RECEIPT_INVALID')
                linked = True
            return RuntimeArtifactResult(True, 'RUNTIME_ARTIFACT_REGISTERED', 'registered',
                                         artifact, True, True, capture_result=capture)
    except StoreBusy:
        return RuntimeArtifactResult(False, 'RUNTIME_ARTIFACT_BUSY', state, artifact, published, linked, True, capture)
    except ArtifactConflict as error:
        busy = str(error) == 'ARTIFACT_STORE_BUSY'
        return RuntimeArtifactResult(False, 'RUNTIME_ARTIFACT_BUSY' if busy else 'RUNTIME_ARTIFACT_CONFLICT',
                                     state, artifact, published, linked, busy, capture)
    except _Rejected as error:
        return RuntimeArtifactResult(False, str(error), state, artifact, published, linked, capture_result=capture)
    except OSError:
        return RuntimeArtifactResult(False, 'RUNTIME_ARTIFACT_IO_FAILED', state, artifact, published, linked,
                                     state == 'registration_pending', capture)
    except ArtifactStoreError as error:
        recoverable = str(error) in ('ARTIFACT_PUBLICATION_FAILED', 'ARTIFACT_LOAD_FAILED', 'ARTIFACT_FILE_UNAVAILABLE')
        return RuntimeArtifactResult(False, 'RUNTIME_ARTIFACT_IO_FAILED' if recoverable else 'RUNTIME_ARTIFACT_VALIDATION_FAILED',
            state, artifact, published, linked, recoverable and state == 'registration_pending', capture)
    except (RunStoreError, ArtifactError, ValueError, TypeError, KeyError, zlib.error):
        return RuntimeArtifactResult(False, 'RUNTIME_ARTIFACT_VALIDATION_FAILED', state,
                                     artifact, published, linked, capture_result=capture)
    except Exception:
        return RuntimeArtifactResult(False, 'RUNTIME_ARTIFACT_INTERNAL_ERROR', state,
                                     artifact, published, linked, capture_result=capture)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Retry known local fixture registration only; never capture/start')
    parser.add_argument('--run-directory', required=True)
    parser.add_argument('--job-id', required=True)
    parser.add_argument('--artifact-root', required=True)
    parser.add_argument('--root-id', required=True)
    args = parser.parse_args(argv)
    try:
        runs = OnlineRunStore(Path(args.run_directory))
        store = ArtifactStore(project_root=runs.directory, roots={},
                              sandbox_roots={args.root_id: Path(args.artifact_root)})
        result = capture_and_register_runtime_fixture(run_store=runs, job_id=args.job_id,
            artifact_store=store, root_id=args.root_id)
    except Exception:
        print('RUNTIME_ARTIFACT_SETUP_FAILED')
        return 1
    print(json.dumps(dict(ok=result.ok, code=result.code, status=result.status,
        artifact_id=result.artifact.artifact_id if result.artifact else '',
        artifact_registered=result.artifact_registered, run_linked=result.run_linked,
        retryable=result.retryable)))
    return 0 if result.ok else 1


if __name__ == '__main__':
    raise SystemExit(main())
