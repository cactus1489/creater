"""Explicit local image selection and shared photographic direction, no transport.

Style intent is not evidence that pixels are photorealistic. Fixture provenance
is retained even when the desired visual style is photographic.
"""
import copy
import hashlib
import json
import math
from pathlib import Path
import re
import struct
import tempfile
from typing import Protocol
import zlib

from app.editor.local_reel import PROJECT_ROOT, run_tool
from app.editor.narration import _safe
from app.image_generator.base import ImageRequest
from app.image_generator.mock_provider import MockImageProvider, validate_png
from app.planner.reel_plan import JOBS_ROOT, validate_plan

STYLE_ID = 'photorealistic_editorial'
COMMON_STYLE = ('실사 편집 사진, 실제 카메라의 자연스러운 사진 질감과 피부·사물 표면, '
                '부드러운 왼쪽 자연 확산광, 중간 강도의 현실적인 그림자, '
                '중립적인 5000K 색온도와 따뜻한 베이지·네이비 색보정, 중간 명암·낮은 채도, '
                '세로 9:16 구성, 과도한 HDR·광택·보정·만화 표현 금지, 이미지 안 제목·자막·로고·워터마크 금지')
NEGATIVE = '이미지 안 글자·자막·제목·워터마크 금지. 만화·일러스트·과도한 HDR·인공 광택·실제 인물 복제 금지.'
SHA = re.compile('[a-f0-9]{64}')


def _hash(raw):
    return hashlib.sha256(raw).hexdigest()


def _digest(value):
    return _hash(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8'))


def _path(value, *, kind='image', exists=False):
    if not isinstance(value, (str, Path)) or '://' in str(value):
        raise ValueError('IMAGE_PATH_INVALID')
    path = Path(value)
    path = path if path.is_absolute() else PROJECT_ROOT / path
    _safe(path, PROJECT_ROOT)
    parts = tuple(p.lower() for p in path.relative_to(PROJECT_ROOT).parts)
    allowed = bool(parts) and parts[0] in ('jobs', 'output')
    if kind == 'config':
        allowed = allowed or bool(parts) and parts[0] == 'config'
    if kind == 'image':
        allowed = allowed or parts[:2] in (('assets', 'scene_images'), ('assets', 'images'))
        allowed = allowed or parts[:3] == ('assets', 'generated', 'morning_reel')
    if not allowed or parts[:2] == ('jobs', 'browser_profiles'):
        raise ValueError('IMAGE_PATH_INVALID')
    if exists:
        _safe(path, PROJECT_ROOT, file=True)
    return path


def _load(path):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('IMAGE_CONFIG_DUPLICATE_FIELD')
            result[key] = value
        return result
    raw = _path(path, kind='config', exists=True).read_bytes()
    return json.loads(raw.decode('utf-8'), object_pairs_hook=pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError('IMAGE_CONFIG_INVALID'))), raw


def _continuity(value):
    if not isinstance(value, dict) or set(value) - {'characters', 'spaces', 'objects'}:
        raise ValueError('IMAGE_CONTINUITY_INVALID')
    result = {}
    for group in ('characters', 'spaces', 'objects'):
        rows = value.get(group, [])
        if not isinstance(rows, list) or len(rows) > 20:
            raise ValueError('IMAGE_CONTINUITY_INVALID')
        seen = set()
        for row in rows:
            if (not isinstance(row, dict) or set(row) != {'id', 'description', 'scene_ids'}
                    or not isinstance(row['id'], str) or not re.fullmatch('[a-zA-Z0-9_-]{1,64}', row['id'])
                    or row['id'] in seen or not isinstance(row['description'], str) or not 1 <= len(row['description'].strip()) <= 2000
                    or not isinstance(row['scene_ids'], list) or not row['scene_ids']
                    or any(type(i) is not int or i not in range(1,6) for i in row['scene_ids'])
                    or len(set(row['scene_ids'])) != len(row['scene_ids'])):
                raise ValueError('IMAGE_CONTINUITY_INVALID')
            seen.add(row['id'])
        result[group] = copy.deepcopy(rows)
    return result


def build_visual_bible(plan, continuity):
    validate_plan(plan)
    bible = {'version': 1, 'visual_style_id': STYLE_ID, 'common_style': COMMON_STYLE,
             'color_grading': '중립 5000K, 따뜻한 베이지·네이비, 낮은 채도, 중간 명암',
             'lighting': '왼쪽에서 들어오는 중간 강도의 부드러운 자연 확산광; 같은 공간의 방향 유지',
             'texture': '실제 카메라 사진의 자연스러운 표면; HDR·인공 광택·만화 보정 금지',
             'camera': '세로 9:16, 미디엄/클로즈업, 과도한 광각 왜곡 없이 피사체 전체 보존',
             'environment': '정돈된 현실적인 직장인 생활 공간; 반복 공간의 구조·소품 배치 고정',
             'maintain': ['색보정·질감·조명', '지정된 인물의 외형·머리·연령대·의상·소품', '지정된 반복 공간·사물의 구조와 배치'],
             'may_change': ['장면별 동작', '촬영 거리와 시점', '명시적으로 다른 장면의 배경'],
             **_continuity(continuity)}
    bible['bible_id'] = _digest(bible)
    return bible


def build_scene_prompts(plan, bible):
    validate_plan(plan)
    if bible.get('visual_style_id') != STYLE_ID or bible.get('common_style') != COMMON_STYLE or bible.get('bible_id') != _digest({k:v for k,v in bible.items() if k != 'bible_id'}):
        raise ValueError('IMAGE_BIBLE_INVALID')
    rows = []
    for scene in plan['scenes']:
        fixed = [r['description'] for group in ('characters','spaces','objects') for r in bible[group] if scene['id'] in r['scene_ids']]
        row = {'scene_id': scene['id'], 'visual_style_id': STYLE_ID, 'visual_bible_ref': bible['bible_id'],
               'message': scene['narration'], 'subject_and_action': scene['video_description'],
               'composition': '본문 이미지 영역 안에 주요 피사체 전체를 중앙 배치; 상단 훅·하단 대사는 렌더러 별도 레이어; 자르기·왜곡 금지',
               'background': bible['environment'], 'camera': bible['camera'], 'lighting': bible['lighting'],
               'fixed_elements': fixed, 'common_style': COMMON_STYLE, 'negative_prompt': NEGATIVE}
        row['prompt'] = (f"Visual Bible {bible['bible_id']} / {STYLE_ID}. {COMMON_STYLE}. "
                         f"메시지(화면에 쓰지 않음): {row['message']}. 대상·행동: {row['subject_and_action']}. "
                         f"구도: {row['composition']}. 배경: {row['background']}. 카메라: {row['camera']}. 조명: {row['lighting']}. "
                         f"고정 요소: {'; '.join(fixed) if fixed else '별도 인물·사물 고정 없음'}. {NEGATIVE}")
        rows.append(row)
    return {'version': 1, 'visual_style_id': STYLE_ID, 'visual_bible_ref': bible['bible_id'], 'scenes': rows}


def _settings(document):
    if (not isinstance(document, dict) or set(document) - {'version','visual_style_id','asset_directory','continuity','scenes','manual_overrides'}
            or type(document.get('version')) is not int or document['version'] != 1
            or document.get('visual_style_id', STYLE_ID) != STYLE_ID):
        raise ValueError('IMAGE_CONFIG_INVALID')
    asset = _path(document.get('asset_directory'), kind='asset')
    result = {'version':1, 'visual_style_id':STYLE_ID, 'asset_directory':asset.relative_to(PROJECT_ROOT).as_posix(),
              'continuity':_continuity(document.get('continuity',{}))}
    for group in ('scenes','manual_overrides'):
        rows = document.get(group, [])
        if not isinstance(rows,list):raise ValueError('IMAGE_CONFIG_INVALID')
        seen, selected = set(), []
        for row in rows:
            if (not isinstance(row,dict) or set(row)-{'scene_id','source','file','review_status','matching_reason'}
                    or type(row.get('scene_id')) is not int or row['scene_id'] not in range(1,6) or row['scene_id'] in seen
                    or row.get('source') not in ('local','generated_local','fixture','exclude') or row.get('review_status','pending') not in ('pending','approved','rejected')
                    or row.get('source') in ('local','generated_local') and 'file' not in row
                    or row.get('source') == 'exclude' and 'file' in row):
                raise ValueError('IMAGE_SELECTION_INVALID')
            if row['source'] == 'generated_local':
                if not isinstance(row.get('matching_reason'), str) or not 1 <= len(row['matching_reason'].strip()) <= 2000:
                    raise ValueError('IMAGE_MATCHING_REASON_INVALID')
            elif 'matching_reason' in row:
                raise ValueError('IMAGE_SELECTION_INVALID')
            seen.add(row['scene_id'])
            entry = {**row, 'review_status':row.get('review_status','pending')}
            if 'file' in entry:
                entry['file'] = _path(entry['file']).relative_to(PROJECT_ROOT).as_posix()
            selected.append(entry)
        result[group] = selected
    return result


class SceneImageProvider(Protocol):
    """Evidence-only boundary for future approved providers; no live dispatcher."""
    def inspect(self, path, ffmpeg, ffprobe): ...


class LocalImageProvider:
    uses_network = False

    def inspect(self, path, ffmpeg, ffprobe):
        path = _path(path)
        suffix = path.suffix.lower()
        if suffix not in ('.png','.jpg','.jpeg','.bmp'):
            raise ValueError('IMAGE_FORMAT_UNSUPPORTED')
        if not path.is_file():raise FileNotFoundError('IMAGE_FILE_MISSING')
        _path(path, exists=True)
        if path.stat().st_size > 32*1024*1024:raise ValueError('IMAGE_SIZE_INVALID')
        raw = path.read_bytes()
        if suffix == '.png':
            try:
                width, height = struct.unpack('>II', raw[16:24])
                _dimensions(width,height)
                # Bound decompression before the existing full CRC/pixel check.
                position, compressed = 8, bytearray()
                while position + 12 <= len(raw):
                    size = struct.unpack('>I', raw[position:position+4])[0]
                    end = position + 8 + size
                    if end + 4 > len(raw):raise ValueError()
                    if raw[position+4:position+8] == b'IDAT':compressed.extend(raw[position+8:end])
                    position = end + 4
                decoder = zlib.decompressobj()
                pixels = decoder.decompress(compressed, (width*3+1)*height+1)
                if len(pixels)!=(width*3+1)*height or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
                    raise ValueError()
                validate_png(path,width,height)
                if not raw.endswith(b'IEND\xaeB`\x82'):raise ValueError()
            except (ValueError,struct.error,zlib.error,IndexError):
                raise ValueError('IMAGE_PNG_INVALID') from None
        else:
            formats = 'jpeg_pipe,bmp_pipe'
            demuxer = 'bmp_pipe' if suffix == '.bmp' else 'jpeg_pipe'
            try:
                data=json.loads(run_tool([str(ffprobe),'-v','error','-protocol_whitelist','file,pipe','-format_whitelist',formats,
                                          '-f',demuxer,'-show_streams','-of','json',str(path)]))
                streams=data['streams']
                if len(streams)!=1 or streams[0]['codec_name'] not in ('mjpeg','bmp'):raise ValueError()
                width,height=streams[0]['width'],streams[0]['height'];_dimensions(width,height)
                run_tool([str(ffmpeg),'-v','error','-xerror','-err_detect','explode','-nostdin','-protocol_whitelist','file,pipe',
                          '-format_whitelist',formats,'-f',demuxer,'-i',str(path),'-map','0:v:0','-frames:v','1','-f','null','-'])
            except (OSError,RuntimeError,ValueError,KeyError,IndexError):
                raise ValueError('IMAGE_DECODE_INVALID') from None
        if path.read_bytes()!=raw:raise ValueError('IMAGE_CHANGED_DURING_VALIDATION')
        divisor=math.gcd(width,height)
        return {'path':path.relative_to(PROJECT_ROOT).as_posix(), 'sha256':_hash(raw),'width':width,'height':height,
                'aspect_ratio':f'{width//divisor}:{height//divisor}','suffix':suffix}


def _dimensions(width,height):
    if (type(width) is not int or type(height) is not int or min(width,height)<128 or max(width,height)>4096
            or width*height>16_000_000 or not .25<=width/height<=4):
        raise ValueError('IMAGE_DIMENSIONS_INVALID')


class OfflineFixtureProvider:
    uses_network = False

    def inspect(self, path, ffmpeg, ffprobe):
        return LocalImageProvider().inspect(path, ffmpeg, ffprobe)

    def write(self, scene_id, output):
        MockImageProvider().generate(ImageRequest(scene_id,'',''),output)


def capture_images(config_path, plan, ffmpeg, ffprobe, *, expected=None):
    validate_plan(plan)
    path=_path(config_path,kind='config',exists=True)
    document,raw=_load(path)
    if expected is not None and (expected['config_path']!=path.relative_to(PROJECT_ROOT).as_posix() or expected['config_sha256']!=_hash(raw)):
        raise ValueError('PIPELINE_IMAGES_INPUT_CHANGED')
    settings=_settings(document)
    auto={s['scene_id']:s for s in settings['scenes']};manual={s['scene_id']:s for s in settings['manual_overrides']}
    rows=[]
    for i in range(1,6):
        selection=manual.get(i,auto.get(i))
        row={'scene_id':i,'requested_path':None,'image_source':'mock_fallback','image_sha256':None,'image_width':540,'image_height':960,
             'suffix':'.png','review_status':'pending','manual_override':i in manual,'fallback_used':True,'reason':'IMAGE_SOURCE_MISSING',
             'photorealism_verified':False}
        if selection is not None:
            row['review_status']=selection['review_status']
            if selection['source']=='exclude' or selection['review_status']=='rejected':
                row['reason']='MANUALLY_EXCLUDED' if i in manual else 'IMAGE_EXCLUDED'
            elif 'file' not in selection:
                row.update(image_source='offline_fixture',fallback_used=False,reason='EXPLICIT_FIXTURE')
            else:
                row['requested_path']=selection['file']
                try:
                    provider = LocalImageProvider() if selection['source'] in ('local','generated_local') else OfflineFixtureProvider()
                    evidence=provider.inspect(selection['file'],ffmpeg,ffprobe)
                    row.update(image_source={'local':'local_image','generated_local':'generated_local','fixture':'offline_fixture'}[selection['source']],
                               image_sha256=evidence['sha256'],image_width=evidence['width'],image_height=evidence['height'],
                               suffix=evidence['suffix'],fallback_used=False,reason='LOCAL_FILE_VALIDATED')
                    if selection['source'] == 'generated_local':
                        row['reason'] = 'GENERATED_LOCAL_FILE_VALIDATED'
                except (ValueError,FileNotFoundError) as error:
                    row['reason']=str(error) if str(error).startswith('IMAGE_') else 'IMAGE_FILE_MISSING'
        if row['fallback_used']:
            row['review_status'] = 'pending'
        rows.append(row)
    binding={'config_path':path.relative_to(PROJECT_ROOT).as_posix(),'config_sha256':_hash(raw),'plan_hash':_digest(plan),'settings':settings,'inputs':rows}
    validate_images_binding(binding)
    if expected is not None and expected!=binding:raise ValueError('PIPELINE_IMAGES_INPUT_CHANGED')
    if path.read_bytes()!=raw:raise ValueError('PIPELINE_IMAGES_INPUT_CHANGED')
    return binding


def validate_images_binding(binding):
    if (not isinstance(binding,dict) or set(binding)!={'config_path','config_sha256','plan_hash','settings','inputs'}
            or not all(isinstance(binding.get(k),str) and SHA.fullmatch(binding[k]) for k in ('config_sha256','plan_hash'))):
        raise ValueError('IMAGE_BINDING_INVALID')
    _path(binding['config_path'],kind='config')
    if _settings(binding['settings'])!=binding['settings']:raise ValueError('IMAGE_BINDING_INVALID')
    rows=binding['inputs']
    fields={'scene_id','requested_path','image_source','image_sha256','image_width','image_height','suffix','review_status','manual_override','fallback_used','reason','photorealism_verified'}
    if not isinstance(rows,list) or len(rows)!=5:raise ValueError('IMAGE_BINDING_INVALID')
    for i,row in enumerate(rows,1):
        if (not isinstance(row,dict) or set(row)!=fields or type(row['scene_id']) is not int or row['scene_id']!=i
                or row['image_source'] not in ('local_image','generated_local','offline_fixture','mock_fallback')
                or row['review_status'] not in ('pending','approved','rejected')
                or any(type(row[k]) is not bool for k in ('manual_override','fallback_used','photorealism_verified'))
                or row['photorealism_verified'] is not False or row['suffix'] not in ('.png','.jpg','.jpeg','.bmp')
                or not isinstance(row['reason'],str)
                or row['image_sha256'] is not None and (not isinstance(row['image_sha256'],str) or not SHA.fullmatch(row['image_sha256']))):
            raise ValueError('IMAGE_BINDING_INVALID')
        if row['image_source'] == 'generated_local' and (row['image_sha256'] is None or row['requested_path'] is None or row['fallback_used']):
            raise ValueError('IMAGE_BINDING_INVALID')
        _dimensions(row['image_width'],row['image_height'])
        if row['requested_path'] is not None:_path(row['requested_path'])


def assert_current_images(config):
    if 'images' not in config:return
    from app.pipeline.models import Blocked
    from app.planner.reel_plan import create_plan
    try:
        capture_images(config['images']['config_path'],create_plan(config['topic'],config['duration']),
                       config['tools']['ffmpeg'],config['tools']['ffprobe'],expected=config['images'])
    except (OSError,ValueError,RuntimeError,KeyError,TypeError):
        raise Blocked('PIPELINE_IMAGES_INPUT_CHANGED') from None


def _publish_image(image, raw):
    if image.exists():
        _path(image, exists=True)
        if image.read_bytes() != raw:
            raise ValueError('IMAGE_ARTIFACT_CHANGED')
        return
    import os
    image.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=image.parent, prefix='.publish-') as temporary:
        candidate = Path(temporary) / 'image'
        candidate.write_bytes(raw)
        os.link(candidate, image)


def prepare_scene_images(run_id, plan, folder, binding):
    from app.flow.state_store import file_lock
    from app.identity.store import identifier
    from app.pipeline.state_store import publish_json
    identifier(run_id)
    validate_images_binding(binding)
    if _digest(plan)!=binding['plan_hash']:raise ValueError('IMAGE_PLAN_CHANGED')
    folder=_path(folder,kind='asset');folder.mkdir(parents=True,exist_ok=True)
    assets=_path(binding['settings']['asset_directory'],kind='asset');assets.mkdir(parents=True,exist_ok=True)
    bible=build_visual_bible(plan,binding['settings']['continuity']);prompts=build_scene_prompts(plan,bible)
    rows=[];paths=[]
    generated=copy.deepcopy(plan)
    selections={row['scene_id']:row for group in ('scenes','manual_overrides') for row in binding['settings'][group]}
    with file_lock(assets/'.scene-images.lock',root=assets):
        for scene,selection,prompt in zip(generated['scenes'],binding['inputs'],prompts['scenes']):
            if selection['image_sha256'] is not None:
                source=_path(selection['requested_path'],exists=True);raw=source.read_bytes()
                if _hash(raw)!=selection['image_sha256']:raise ValueError('IMAGE_SOURCE_CHANGED')
            else:
                with tempfile.TemporaryDirectory(dir=folder,prefix='.fixture-') as temporary:
                    fixture=Path(temporary)/'fixture.png';OfflineFixtureProvider().write(scene['id'],fixture);raw=fixture.read_bytes()
            sha=_hash(raw);image=_path(assets/(sha+selection['suffix']))
            _publish_image(image, raw)
            # Existing receipts deliberately accept run-owned files only. Keep a
            # sealed byte-for-byte snapshot without expanding that boundary.
            snapshot=_path(folder/'images'/image.name)
            _publish_image(snapshot, raw)
            relative=image.relative_to(PROJECT_ROOT).as_posix()
            scene.pop('video_path',None);scene['image_path']=str(snapshot)
            rows.append({**selection,'run_id':run_id,'visual_style_id':STYLE_ID,'prompt':prompt['prompt'],
                         'image_path':relative,'render_image_path':snapshot.relative_to(PROJECT_ROOT).as_posix(),
                         'image_sha256':sha,'original_path':selection['requested_path']})
            if selection['image_source'] == 'generated_local':
                rows[-1].update(source_path=selection['requested_path'],sha256=sha,width=selection['image_width'],height=selection['image_height'],
                                matching_reason=selections[scene['id']]['matching_reason'],generation_origin='user_supplied_ai_generated',
                                review_methods={'technical_validation':'local_file_format_dimensions_sha256',
                                                'matching_reason':'caller_annotation',
                                                'human_visual_review':'not_attested_by_program'})
            paths.append(snapshot)
        generated['image_generation']={'provider':'local_scene_images','kind':'scene_image_selection','external_api_used':False,
                                       'visual_style_id':STYLE_ID,'photorealism_verified':False}
        review={'version':1,'run_id':run_id,'visual_style_id':STYLE_ID,'external_api_used':False,'submission_allowed':False,'scenes':rows}
        documents={'source_script.json':plan,'script.generated.json':generated,'visual-bible.json':bible,
                   'scene-image-prompts.json':prompts,'image-review.json':review,
                   'image-hashes.json':{'version':1,'scenes':[{k:r[k] for k in ('scene_id','image_path','image_sha256','image_source','original_path')} for r in rows]}}
        for name,document in documents.items():publish_json(folder/name,document)
    return [*(folder/name for name in documents),*dict.fromkeys(paths)]


def main(argv=None):
    """Prepare a standalone review bundle without running the video Pipeline."""
    import argparse
    from app.editor.script_reel import load_script
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--script', required=True)
    parser.add_argument('--image-config', required=True)
    parser.add_argument('--output-dir', required=True)
    parser.add_argument('--run-id', required=True)
    parser.add_argument('--ffmpeg', default='ffmpeg')
    parser.add_argument('--ffprobe', default='ffprobe')
    args = parser.parse_args(argv)
    plan, _ = load_script(_path(args.script, kind='config', exists=True))
    binding = capture_images(args.image_config, plan, args.ffmpeg, args.ffprobe)
    folder = _path(args.output_dir, kind='asset')
    prepare_scene_images(args.run_id, plan, folder, binding)
    print(json.dumps({'status':'review_required','render_executed':False,'external_api_used':False,
                      'submission_allowed':False,'review_manifest':str(folder/'image-review.json')},ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
