"""Post-register only the sealed Fake Flow outputs of one completed pipeline.

No pipeline execution, media reads, rendering, engine ticks, or job creation.
The first payload read is state JSON; an audio key rejects the run immediately,
before legacy config validation could resolve audio paths or compute hashes.
Pipeline v1 state is validated from that same snapshot, never reread via read().
"""

import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from app.editor.local_reel import PROJECT_ROOT
from app.identity.store import identifier
from app.pipeline import state_store as pipeline_state
from app.pipeline.state_store import PipelineStore, file_hash
from app.pipeline.models import STAGES, digest, validate_config
from app.flow.artifacts import relative_path
from app.flow.artifact_store import ArtifactStore
from app.flow.artifact_registration import RegistrationResult, RegistrationError, RegistrationBusy, RegistrationConflict
from app.flow.fake_adapter import FakeFlowAdapter
from app.flow.fake_runner import run_fake_job_once
from app.flow.models import JobState, TaskSpec, GenerationSettings
from app.flow.policy import RunApproval, DailyLimits
from app.flow.state_store import StoreBusy


# Shared Flow files are shared across runs: never derive this ID from run_id.
ROOT_ID = 'pipeline_fake_results'
_SHA = re.compile(r'[0-9a-f]{64}\Z')


class PipelineRegistrationError(ValueError):
    """Invalid, incomplete, audio-bearing, or inconsistent pipeline evidence."""


@dataclass(frozen=True)
class PipelineRegistrationReport:
    run_id: str
    pipeline_status: str
    registration_status: str
    registrations: tuple[RegistrationResult, ...]
    failed_job_id: str | None = None
    error: str | None = None

    @property
    def registered(self):
        return self.registration_status == 'completed'

    def to_dict(self):
        return {'pipeline': {'run_id': self.run_id, 'status': self.pipeline_status, 'mode': 'local-mock'},
                'registration': {'status': self.registration_status, 'registered': self.registered,
                    'count': len(self.registrations), 'root_id': ROOT_ID,
                    'failed_job_id': self.failed_job_id, 'error': self.error,
                    'items': [{'job_id': item.artifact.metadata['job_id'],
                               'artifact_id': item.artifact.artifact_id,
                               'relative_path': item.artifact.relative_path,
                               'sha256': item.artifact.sha256} for item in self.registrations]}}


def _need(condition, code='FAKE_PIPELINE_EVIDENCE_MISMATCH'):
    if not condition: raise PipelineRegistrationError(code)


def _unique_pairs(pairs):
    document = {}
    for key, value in pairs:
        _need(key not in document, 'FAKE_PIPELINE_DUPLICATE_JSON_FIELD')
        document[key] = value
    return document


def _read_json(path):
    try:
        with path.open('rb') as stream:
            info = os.fstat(stream.fileno())
            _need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'FAKE_PIPELINE_METADATA_FILE_INVALID')
            raw = stream.read()
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_pairs,
            parse_constant=lambda _: (_ for _ in ()).throw(PipelineRegistrationError('FAKE_PIPELINE_NONFINITE_JSON')))
    except (OSError, UnicodeError, ValueError, RecursionError):
        raise PipelineRegistrationError('FAKE_PIPELINE_METADATA_UNAVAILABLE_OR_CORRUPT') from None
    _need(isinstance(value, dict), 'FAKE_PIPELINE_METADATA_NOT_OBJECT')
    return value, raw


def _safe(boundary, path):
    return boundary.resolve('project', Path(path).relative_to(PROJECT_ROOT).as_posix())


def _output_path(boundary, store, value):
    relative_path(value)
    path = _safe(boundary, PROJECT_ROOT.joinpath(*value.split('/')))
    _need(store.artifact_path(value) == path, 'FAKE_PIPELINE_OUTPUT_PATH_INVALID')
    return path


def _completed_state(state, run_id, store, boundary):
    # This is deliberately checked before validate_config/digest/path traversal.
    _need(isinstance(state.get('config'), dict), 'FAKE_PIPELINE_CONFIG_INVALID')
    _need('audio' not in state['config'] and 'audio_validation' not in state,
          'FAKE_PIPELINE_AUDIO_NOT_ALLOWED')
    fields = {'schema_version', 'config', 'config_hash', 'mode', 'status', 'created_at',
              'updated_at', 'error', 'final_video', 'steps'}
    _need(set(state) == fields and type(state['schema_version']) is int and state['schema_version'] == 1,
          'FAKE_PIPELINE_STATE_SCHEMA_INVALID')
    _need(state['status'] == 'completed' and state['error'] is None, 'FAKE_PIPELINE_NOT_COMPLETED')
    validate_config(state['config'])
    _need(state['mode'] == 'local-mock' and state['config']['run_id'] == run_id
          and state['config_hash'] == digest(state['config']), 'FAKE_PIPELINE_CONFIG_CHANGED')
    _need(isinstance(state['steps'], dict) and set(state['steps']) == set(STAGES))
    row_fields = {'status', 'attempts', 'input_hash', 'outputs', 'work', 'started_at', 'finished_at', 'error'}
    previous = []
    for name in STAGES:
        row = state['steps'][name]
        _need(isinstance(row, dict) and set(row) == row_fields and row['status'] == 'completed'
              and row['error'] is None and type(row['attempts']) is int and row['attempts'] >= 0,
              'FAKE_PIPELINE_STAGE_NOT_COMPLETED')
        _need(isinstance(row['outputs'], list) and bool(row['outputs']), 'FAKE_PIPELINE_OUTPUTS_MISSING')
        expected = digest({'stage_version': 1, 'stage': name, 'config_hash': state['config_hash'],
                           'previous_outputs': previous})
        _need(row['input_hash'] == expected, 'FAKE_PIPELINE_STAGE_INPUT_CHANGED')
        for output in row['outputs']:
            _need(isinstance(output, dict) and set(output) == {'path', 'sha256'}
                  and isinstance(output['sha256'], str) and _SHA.fullmatch(output['sha256']) is not None)
            _output_path(boundary, store, output['path'])  # Metadata/path checks only; no media bytes.
        if row['work'] is not None:
            _need(_output_path(boundary, store, row['work']).is_relative_to(store.output))
        previous.extend(row['outputs'])
    _need(state['final_video'] == state['steps']['render']['outputs'][0]['path'])


def _sealed_outputs(store, state, name, boundary):
    row = state['steps'][name]
    receipt, _ = _read_json(_safe(boundary, store.root / 'receipts' / f'{name}.json'))
    _need(set(receipt) == {'stage', 'input_hash', 'outputs'} and receipt['stage'] == name
          and receipt['input_hash'] == row['input_hash'] and receipt['outputs'] == row['outputs'],
          'FAKE_PIPELINE_RECEIPT_CHANGED')
    paths = [_output_path(boundary, store, entry['path']) for entry in receipt['outputs']]
    if name == 'requests':
        _need(paths == [store.root / 'scene_requests.json'], 'FAKE_PIPELINE_REQUEST_OUTPUTS_INVALID')
    else:
        _need(len(paths) == 6 and paths[0] == store.root / 'flow_results.json'
              and all(path.parent == store.flow_root / 'state/downloads'
                      and path.name.endswith('.fake_artifact.json') for path in paths[1:]),
              'FAKE_PIPELINE_FLOW_OUTPUTS_INVALID')
    for path in paths:
        info = path.stat()
        _need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'FAKE_PIPELINE_OUTPUT_FILE_INVALID')
    for entry, path in zip(receipt['outputs'], paths):
        _need(file_hash(path) == entry['sha256'], 'FAKE_PIPELINE_OUTPUT_HASH_MISMATCH')
    return paths


def _sealed_json(path, output):
    document, raw = _read_json(path)
    _need(hashlib.sha256(raw).hexdigest() == output['sha256'], 'FAKE_PIPELINE_OUTPUT_HASH_MISMATCH')
    return document


def _prepare(run_id):
    identifier(run_id)
    boundary = ArtifactStore(project_root=PROJECT_ROOT, roots={'project': PROJECT_ROOT})
    state_path = _safe(boundary, pipeline_state.RUNS_ROOT / run_id / 'pipeline_state.json')
    state, _ = _read_json(state_path)
    # Reject audio before PipelineStore.read(), config validation, receipt reads,
    # hashes, or resolution of any path declared in the config/state outputs.
    _need(isinstance(state.get('config'), dict))
    _need('audio' not in state['config'] and 'audio_validation' not in state, 'FAKE_PIPELINE_AUDIO_NOT_ALLOWED')
    store = PipelineStore(run_id)
    _need(store.path == state_path)
    _completed_state(state, run_id, store, boundary)
    request_paths = _sealed_outputs(store, state, 'requests', boundary)
    flow_paths = _sealed_outputs(store, state, 'flow', boundary)
    requests = _sealed_json(request_paths[0], state['steps']['requests']['outputs'][0])
    flow = _sealed_json(flow_paths[0], state['steps']['flow']['outputs'][0])
    _need(type(requests.get('schema_version')) is int and requests['schema_version'] == 1
          and requests.get('mode') == 'local-mock' and requests.get('personal_references') is False
          and requests.get('external_api_used') is False)
    scenes = requests.get('scenes')
    _need(isinstance(scenes, list) and len(scenes) == 5)
    scene_map = {}
    for scene in scenes:
        _need(isinstance(scene, dict) and type(scene.get('scene_id')) is int
              and isinstance(scene.get('prompt'), str) and isinstance(scene.get('negative_prompt'), str))
        _need(scene['scene_id'] not in scene_map)
        scene_map[scene['scene_id']] = scene
    _need(set(flow) == {'source', 'not_media', 'unit', 'simulation', 'jobs'}
          and flow['source'] == 'fake_flow_metadata_only' and flow['not_media'] is True
          and flow['simulation'] is True and flow['unit'] == 'FLOW_CREDIT')
    rows = flow['jobs']
    _need(isinstance(rows, list) and len(rows) == 5)
    _safe(boundary, store.flow_store.path)
    info = store.flow_store.path.stat()
    _need(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, 'FAKE_PIPELINE_FLOW_STATE_INVALID')
    jobs = store.flow_store.read_snapshot()
    backend_path = _safe(boundary, store.flow_root / 'backend/fake_backend.json')
    backend, _ = _read_json(backend_path)
    _need(type(backend.get('schema_version')) is int and backend['schema_version'] == 1
          and backend.get('simulation') is True and isinstance(backend.get('operations'), dict))
    operations = backend['operations']
    _need(all(isinstance(value, dict) and isinstance(value.get('asset_id'), str) for value in operations.values()))
    selected, seen_scenes = {}, set()
    row_fields = {'scene_id', 'job_id', 'not_media', 'asset_id', 'operation_key', 'attempts', 'path'}
    for index, row in enumerate(rows, start=1):
        _need(isinstance(row, dict) and set(row) == row_fields and type(row['scene_id']) is int
              and row['scene_id'] in scene_map and row['scene_id'] not in seen_scenes)
        seen_scenes.add(row['scene_id'])
        identifier(row['job_id'])
        _need(row['job_id'] in jobs)
        job = jobs[row['job_id']]
        _need(job.state in (JobState.DOWNLOADED, JobState.REVIEWED) and job.task.contains_personal_media is False)
        prompt = scene_map[row['scene_id']]
        prompt_hash = digest({'prompt': prompt['prompt'], 'negative_prompt': prompt['negative_prompt']})
        expected_task = TaskSpec(job.task.job_id, job.task.work_date, row['scene_id'], prompt_hash,
            (digest('synthetic-no-personal-reference-v1'),), GenerationSettings('fake-image-v1', 'image'), project_id='local_mock')
        _need(job.task.input_key == expected_task.input_key, 'FAKE_PIPELINE_JOB_INPUT_MISMATCH')
        _need(row['not_media'] is True and row['asset_id'] == job.asset_id
              and row['operation_key'] == job.operation_key and type(row['attempts']) is int
              and row['attempts'] == job.attempts, 'FAKE_PIPELINE_JOB_IDENTITY_MISMATCH')
        path = _output_path(boundary, store, row['path'])
        _need(path == flow_paths[index] == PROJECT_ROOT / job.result_file_path
              and path == store.flow_root / 'state/downloads' / f'{job.task.job_id}.fake_artifact.json')
        _need(job.operation_key in operations, 'FAKE_PIPELINE_BACKEND_OPERATION_MISSING')
        operation = operations[job.operation_key]
        _need(operation.get('outcome') == 'completed' and operation.get('asset_id') == job.asset_id
              and operation.get('input_key') == job.task.input_key and type(operation.get('outputs')) is int
              and operation['outputs'] == job.task.settings.outputs
              and sum(value['asset_id'] == job.asset_id for value in operations.values()) == 1,
              'FAKE_PIPELINE_BACKEND_MISMATCH')
        expected = {'kind': 'fake_flow_metadata_only', 'not_media': True, 'asset_id': job.asset_id,
                    'operation_key': job.operation_key, 'outputs': operation['outputs']}
        _, raw = _read_json(path)
        _need(raw == (json.dumps(expected, indent=2) + '\n').encode('utf-8'), 'FAKE_PIPELINE_RESULT_CHANGED')
        selected.setdefault(job.task.job_id, job)  # Equal inputs may legitimately share one Job.
    return store, state, tuple(selected.values())


def register_completed_pipeline(run_id) -> PipelineRegistrationReport:
    """Preflight all selected evidence, then register once per unique Job.

    Validation rejects before registration. Runtime registration failures return
    completed items plus a distinct failure status. Retry this API explicitly;
    successful manifests remain reusable and no pipeline retry is performed.
    """
    try:
        store, state, jobs = _prepare(run_id)
        adapter = FakeFlowAdapter(store.flow_root / 'backend', scenario=state['config']['fake_scenario'])
        artifacts = ArtifactStore(project_root=PROJECT_ROOT,
            roots={ROOT_ID: store.flow_root / 'state/downloads'})
    except PipelineRegistrationError:
        raise
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise PipelineRegistrationError('FAKE_PIPELINE_VALIDATION_FAILED') from None
    registered = []
    for job in jobs:
        try:
            result = run_fake_job_once(state_store=store.flow_store, adapter=adapter,
                job_id=job.task.job_id, approval=RunApproval(), artifact_store=artifacts,
                root_id=ROOT_ID, project_root=PROJECT_ROOT, rules=[], limits=DailyLimits(5, '10'), start=False)
            _need(result.registered and result.registration is not None)
            artifact = result.registration.artifact
            _need(artifact.asset_id == job.asset_id and artifact.operation_key == job.operation_key)
            registered.append(result.registration)
        except (RegistrationBusy, StoreBusy):
            status, error = 'busy', 'FAKE_PIPELINE_REGISTRATION_BUSY'
        except RegistrationConflict:
            status, error = 'conflict', 'FAKE_PIPELINE_REGISTRATION_CONFLICT'
        except (RegistrationError, OSError, ValueError):
            status, error = 'failed', 'FAKE_PIPELINE_REGISTRATION_FAILED'
        else:
            continue
        return PipelineRegistrationReport(run_id, 'completed', status, tuple(registered), job.task.job_id, error)
    return PipelineRegistrationReport(run_id, 'completed', 'completed', tuple(registered))


def main(argv=None):
    parser = argparse.ArgumentParser(description='Post-register completed silent local-mock Flow metadata only.')
    parser.add_argument('--run-id', required=True)
    args = parser.parse_args(argv)
    try:
        report = register_completed_pipeline(args.run_id)
    except PipelineRegistrationError as error:
        print(json.dumps({'pipeline': {'run_id': args.run_id, 'status': 'unverified'},
                          'registration': {'status': 'rejected', 'registered': False, 'count': 0, 'error': str(error)}}))
        return 2
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    return {'completed': 0, 'busy': 3, 'conflict': 4, 'failed': 5}[report.registration_status]


if __name__ == '__main__':
    raise SystemExit(main())
