"""Strict offline scene cues, bounded image filters and local SFX evidence.

No speech recognition, effect downloads or service submission. Cue times are
explicit scene-relative annotations, not inferred word timings.
"""
import copy
import hashlib
import json
import math
from pathlib import Path
import re

from app.editor.local_reel import PROJECT_ROOT
from app.planner.reel_plan import validate_plan

ANIMATION_TYPES={'static','zoom_in','zoom_out','fade_in','fade_out','slide_up','slide_down','emphasis'}
SOUND_TYPES={'pop','whoosh','ding','impact','tap'}
MAX_SFX_VOLUME=0.25
SFX_PEAK_LIMIT=0.12
BACKGROUND='0x1c2738'


def _fail(code): raise ValueError(code)


def _integer(value,minimum=0):
    return type(value) is int and value>=minimum


def _number(value,minimum=0,maximum=MAX_SFX_VOLUME):
    return type(value) in (int,float) and math.isfinite(value) and minimum<=value<=maximum


def _animation(value,scene_ms):
    if not isinstance(value,dict) or set(value)-{'type','start_ms','duration_ms'}:
        _fail('ANIMATION_CONFIG_INVALID')
    kind=value.get('type','static')
    if not isinstance(kind,str) or kind not in ANIMATION_TYPES: _fail('ANIMATION_CONFIG_INVALID')
    start=value.get('start_ms',0); duration=value.get('duration_ms',0 if kind=='static' else 1200)
    if (not _integer(start) or not _integer(duration) or start+duration>scene_ms
            or (kind=='static' and (start!=0 or duration!=0)) or (kind!='static' and duration==0)):
        _fail('ANIMATION_TIME_INVALID')
    return {'type':kind,'start_ms':start,'duration_ms':duration}


def _sound_specs(items,scene_ms):
    if not isinstance(items,list) or len(items)>8: _fail('SFX_CONFIG_INVALID')
    result=[]
    for row in items:
        if (not isinstance(row,dict) or set(row)!={'type','file','at_ms','volume'}
                or not isinstance(row['type'],str) or row['type'] not in SOUND_TYPES
                or not isinstance(row['file'],str) or not row['file'].strip()
                or not _integer(row['at_ms']) or row['at_ms']>=scene_ms or not _number(row['volume'])):
            _fail('SFX_CONFIG_INVALID')
        result.append(dict(row))
    return result


def normalize_effects(document,plan):
    validate_plan(plan)
    if (not isinstance(document,dict) or set(document)-{'version','scenes'}
            or type(document.get('version',1)) is not int or document.get('version',1)!=1
            or not isinstance(document.get('scenes',[]),list)):
        _fail('EFFECTS_CONFIG_INVALID')
    supplied={}
    for row in document.get('scenes',[]):
        if (not isinstance(row,dict) or set(row)-{'scene_id','animation','sound_effects'}
                or not _integer(row.get('scene_id'),1) or row['scene_id'] not in range(1,6)
                or row['scene_id'] in supplied): _fail('EFFECTS_SCENE_INVALID')
        supplied[row['scene_id']]=row
    scenes=[]
    for scene in plan['scenes']:
        if type(scene['id']) is not int: _fail('EFFECTS_SCENE_INVALID')
        row=supplied.get(scene['id'],{}); length=scene['duration_seconds']*1000
        scenes.append({'scene_id':scene['id'],'start_ms':scene['start_seconds']*1000,'end_ms':scene['end_seconds']*1000,
                       'animation':_animation(row.get('animation',{}),length),
                       'sound_effects':_sound_specs(row.get('sound_effects',[]),length)})
    return {'version':1,'duration_ms':plan['duration_seconds']*1000,'scenes':scenes}


def _sound_path(value,*,exists=False):
    if (not isinstance(value,str) or '://' in value or value.startswith(('//','\\\\'))
            or '..' in Path(value).parts): _fail('SFX_PATH_INVALID')
    path=Path(value);path=path if path.is_absolute() else PROJECT_ROOT/path
    try: relative=path.relative_to(PROJECT_ROOT)
    except ValueError: _fail('SFX_PATH_INVALID')
    parts=tuple(v.lower() for v in relative.parts)
    if (not parts or not (parts[:2]==('assets','sfx') or parts[0] in ('jobs','output'))
            or parts[:2]==('jobs','browser_profiles')): _fail('SFX_PATH_INVALID')
    from app.editor.audio import AUDIO_EXTENSIONS
    if path.suffix.lower() not in AUDIO_EXTENSIONS: _fail('SFX_PATH_INVALID')
    from app.editor.narration import _safe
    try: _safe(path,PROJECT_ROOT)
    except (OSError,ValueError): _fail('SFX_PATH_INVALID')
    if exists:
        if not path.is_file(): _fail('SFX_FILE_MISSING')
        try: _safe(path,PROJECT_ROOT,file=True)
        except (OSError,ValueError): _fail('SFX_PATH_INVALID')
    return path


def _budget(inputs):
    points=[]
    for row in inputs:
        points.extend(((row['global_at_ms'],row['volume']),
                       (row['global_at_ms']+row['duration_seconds']*1000,-row['volume'])))
    current=0
    for _,delta in sorted(points):
        current+=delta
        if current>MAX_SFX_VOLUME+1e-9: _fail('SFX_OVERLAP_VOLUME_EXCEEDED')


def _snapshot(settings):
    if (not isinstance(settings,dict) or set(settings)!={'version','duration_ms','scenes'}
            or type(settings['version']) is not int or settings['version']!=1
            or not _integer(settings['duration_ms']) or settings['duration_ms']%1000 or not 20000<=settings['duration_ms']<=30000
            or not isinstance(settings['scenes'],list) or len(settings['scenes'])!=5):
        _fail('EFFECTS_BINDING_INVALID')
    previous=0
    for index,row in enumerate(settings['scenes'],1):
        if (not isinstance(row,dict) or set(row)!={'scene_id','start_ms','end_ms','animation','sound_effects'}
                or type(row['scene_id']) is not int or row['scene_id']!=index or not _integer(row['start_ms'])
                or not _integer(row['end_ms']) or row['start_ms']%1000 or row['end_ms']%1000
                or row['start_ms']!=previous or row['end_ms']<=previous or (index==1 and row['end_ms']!=3000)):
            _fail('EFFECTS_BINDING_INVALID')
        length=row['end_ms']-row['start_ms']
        if _animation(row['animation'],length)!=row['animation']: _fail('EFFECTS_BINDING_INVALID')
        _sound_specs(row['sound_effects'],length)
        previous=row['end_ms']
    if previous!=settings['duration_ms']: _fail('EFFECTS_BINDING_INVALID')


def validate_effects_binding(binding):
    from app.editor.audio import _local_path
    if (not isinstance(binding,dict) or set(binding)!={'config_path','config_sha256','settings','inputs'}
            or not isinstance(binding['config_path'],str) or not isinstance(binding['config_sha256'],str)
            or re.fullmatch('[a-f0-9]{64}',binding['config_sha256']) is None): _fail('EFFECTS_BINDING_INVALID')
    path=_local_path(binding['config_path'],PROJECT_ROOT)
    if path.suffix.lower()!='.json' or path.relative_to(PROJECT_ROOT).as_posix()!=binding['config_path']:
        _fail('EFFECTS_BINDING_INVALID')
    settings=binding['settings'];_snapshot(settings)
    inputs=binding['inputs']
    if not isinstance(inputs,list): _fail('EFFECTS_BINDING_INVALID')
    declared=[(s,cue) for s in settings['scenes'] for cue in s['sound_effects']]
    if len(inputs)!=len(declared): _fail('EFFECTS_BINDING_INVALID')
    for row,(scene,cue) in zip(inputs,declared):
        if (not isinstance(row,dict) or set(row)!={'role','scene_id','type','path','sha256','duration_seconds','at_ms','global_at_ms','volume'}
                or row['role']!='sound_effect' or type(row['scene_id']) is not int or row['scene_id']!=scene['scene_id']
                or not isinstance(row['path'],str) or row['path']!=cue['file'] or row['type']!=cue['type']
                or not _integer(row['at_ms']) or row['at_ms']!=cue['at_ms']
                or not _integer(row['global_at_ms']) or row['global_at_ms']!=scene['start_ms']+row['at_ms']
                or not _number(row['volume']) or row['volume']!=cue['volume']
                or not isinstance(row['sha256'],str) or re.fullmatch('[a-f0-9]{64}',row['sha256']) is None
                or not _number(row['duration_seconds'],0,30) or row['duration_seconds']<=0):
            _fail('EFFECTS_BINDING_INVALID')
        if _sound_path(row['path']).relative_to(PROJECT_ROOT).as_posix()!=row['path']: _fail('EFFECTS_BINDING_INVALID')
        if row['global_at_ms']+row['duration_seconds']*1000>scene['end_ms']+1e-6:
            _fail('SFX_DURATION_EXCEEDS_SCENE')
    _budget(inputs)


def capture_effects(config,plan,ffprobe,*,expected=None):
    from app.editor.audio import _local_path,AudioSettings,resolve_audio_inputs
    from app.editor.layout import _read
    from app.pipeline.models import Blocked
    path=_local_path(str(config),Path.cwd())
    if path.suffix.lower()!='.json': _fail('EFFECTS_CONFIG_INVALID')
    raw_hash=hashlib.sha256(path.read_bytes()).hexdigest()
    if expected is not None:
        validate_effects_binding(expected)
        if expected['config_path']!=path.relative_to(PROJECT_ROOT).as_posix() or expected['config_sha256']!=raw_hash:
            raise Blocked('PIPELINE_EFFECTS_INPUT_CHANGED')
    try: document=_read(path)
    except (ValueError,UnicodeError): _fail('EFFECTS_CONFIG_INVALID')
    settings=normalize_effects(document,plan);inputs=[];cache={}
    for scene in settings['scenes']:
        for cue in scene['sound_effects']:
            candidate=_sound_path(cue['file'],exists=True)
            relative=candidate.relative_to(PROJECT_ROOT).as_posix();cue['file']=relative
            digest=hashlib.sha256(candidate.read_bytes()).hexdigest()
            if expected is not None:
                previous=expected['inputs'][len(inputs)] if len(inputs)<len(expected['inputs']) else None
                if previous is None or previous['path']!=relative or previous['sha256']!=digest:
                    raise Blocked('PIPELINE_EFFECTS_INPUT_CHANGED')
            if relative not in cache:
                try: evidence=resolve_audio_inputs(AudioSettings(voice=str(candidate)),PROJECT_ROOT,Path(ffprobe))[0]
                except (OSError,RuntimeError,ValueError,KeyError,IndexError): _fail('SFX_AUDIO_INVALID')
                if evidence['sha256']!=digest: raise Blocked('PIPELINE_EFFECTS_INPUT_CHANGED')
                cache[relative]=evidence
            evidence=cache[relative]
            inputs.append({'role':'sound_effect','scene_id':scene['scene_id'],'type':cue['type'],'path':relative,
                           'sha256':digest,'duration_seconds':evidence['duration_seconds'],'at_ms':cue['at_ms'],
                           'global_at_ms':scene['start_ms']+cue['at_ms'],'volume':cue['volume']})
    binding={'config_path':path.relative_to(PROJECT_ROOT).as_posix(),'config_sha256':raw_hash,'settings':settings,'inputs':inputs}
    validate_effects_binding(binding)
    if expected is not None and binding!=expected: raise Blocked('PIPELINE_EFFECTS_INPUT_CHANGED')
    if hashlib.sha256(path.read_bytes()).hexdigest()!=raw_hash: raise Blocked('PIPELINE_EFFECTS_INPUT_CHANGED')
    for row in inputs:
        if hashlib.sha256(_sound_path(row['path'],exists=True).read_bytes()).hexdigest()!=row['sha256']:
            raise Blocked('PIPELINE_EFFECTS_INPUT_CHANGED')
    return binding


def assert_current_effects(config):
    if 'effects' not in config:return
    from app.planner.reel_plan import create_plan
    from app.pipeline.models import Blocked
    try:
        row=config['effects'];validate_effects_binding(row)
        capture_effects(PROJECT_ROOT/row['config_path'],create_plan(config['topic'],config['duration']),
                        config['tools']['ffprobe'],expected=row)
    except (OSError,ValueError,RuntimeError,KeyError,TypeError):
        raise Blocked('PIPELINE_EFFECTS_INPUT_CHANGED') from None


def animation_filter(layout,animation,*,scene_id=None):
    from app.editor.layout import media_filter
    animation=_animation(animation,30000)
    kind=animation['type']
    if kind=='static':return media_filter(layout,scene_id=scene_id)
    if layout is None:_fail('ANIMATION_LAYOUT_REQUIRED')
    box=layout.image_for(scene_id)
    if any(v%2 for v in (box.x,box.y,box.width,box.height)): _fail('ANIMATION_VIEWPORT_NOT_EVEN')
    w,h=box.width,box.height
    background=BACKGROUND if layout.editorial is None else '0x'+layout.editorial['background']
    start=animation['start_ms']/1000;duration=animation['duration_ms']/1000
    prefix=(f"scale=w='min(iw,{w})':h='min(ih,{h})':force_original_aspect_ratio=decrease:force_divisible_by=2:reset_sar=1,"
            'setsar=1,fps=30,setpts=PTS-STARTPTS,')
    if layout.editorial is not None and layout.editorial['upscale_images']:
        prefix=f'scale=w={w}:h={h}:force_original_aspect_ratio=decrease:force_divisible_by=2:reset_sar=1,setsar=1,fps=30,setpts=PTS-STARTPTS,'
    end=f'pad={layout.width}:{layout.height}:{box.x}:{box.y}:color={background},setsar=1,fps=30,setpts=PTS-STARTPTS'
    if kind in ('zoom_in','zoom_out','emphasis'):
        p=f'clip((on/30-{start:.6f})/{duration:.6f},0,1)'
        value=p if kind=='zoom_in' else f'(1-({p}))' if kind=='zoom_out' else f'sin(PI*({p}))'
        return (prefix+f'scale=trunc(iw*0.9/2)*2:trunc(ih*0.9/2)*2,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color={background},'
                f"zoompan=z='1+(1/9)*({value})':x='(iw-iw/zoom)/2':y='(ih-ih/zoom)/2':d=1:s={w}x{h}:fps=30,"+end)
    viewport=prefix+f'pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color={background},'
    if kind in ('fade_in','fade_out'):
        return viewport+f'fade=t={"in" if kind=="fade_in" else "out"}:st={start:.6f}:d={duration:.6f}:color={background},'+end
    p=f'clip((n/30-{start:.6f})/{duration:.6f},0,1)'
    y=f'{h}*({p})' if kind=='slide_up' else f'{h}*(1-({p}))'
    stack='[blank][image]' if kind=='slide_up' else '[image][blank]'
    return (viewport+'split[image][blank_source];[blank_source]drawbox=x=0:y=0:w=iw:h=ih:color='+background+':t=fill[blank];'
            +stack+f"vstack=inputs=2,crop=w={w}:h={h}:x=0:y='{y}':exact=1,"+end)


def effects_manifest(plan,media,binding,layout=None):
    validate_effects_binding(binding)
    settings=binding['settings']
    document={'scenes':[{key:row[key] for key in ('scene_id','animation','sound_effects')} for row in settings['scenes']]}
    if normalize_effects(document,plan)!=settings: _fail('EFFECTS_PLAN_MISMATCH')
    if (not isinstance(media,list) or len(media)!=len(settings['scenes'])
            or any(not isinstance(item,dict) or type(item.get('scene_id')) is not int
                   or item['scene_id']!=scene['scene_id'] or item.get('type') not in ('image','video','color')
                   for scene,item in zip(settings['scenes'],media))): _fail('EFFECTS_MEDIA_MISMATCH')
    scenes=[]
    for scene,item in zip(binding['settings']['scenes'],media):
        active=item['type']=='image' and scene['animation']['type']!='static'
        scenes.append({'scene_id':scene['scene_id'],'media_type':item['type'],'animation':scene['animation'],
                       'animation_status':'applied' if active else 'static' if scene['animation']['type']=='static' else 'skipped_no_image',
                       'filter':animation_filter(layout,scene['animation'],scene_id=scene['scene_id']) if active else None})
    return {'version':1,'binding':copy.deepcopy(binding),'scenes':scenes,'sfx_peak_before_volume':SFX_PEAK_LIMIT,
            'max_sfx_volume':MAX_SFX_VOLUME,'voice_ducking':'sfx_sidechain_only_voice_is_not_ducked',
            'timing':'explicit_scene_relative_ms_quantized_to_30fps_for_images'}


def append_sound_effects(inputs,filters,labels,records,sounds,duration):
    from app.editor.audio import AUDIO_FORMATS
    _budget(sounds)
    sound_labels=[]
    for offset,row in enumerate(sounds,1):
        if (not _number(row['volume']) or not _integer(row['global_at_ms'])
                or row['global_at_ms']/1000+row['duration_seconds']>duration+1e-9): _fail('SFX_CONFIG_INVALID')
        candidate=_sound_path(row['path'])
        index=len(records)+offset
        inputs.extend(['-protocol_whitelist','file,pipe','-format_whitelist',AUDIO_FORMATS,'-i',str(candidate)])
        label=f'sfx{offset}'
        filters.append(f'[{index}:a:0]asetpts=PTS-STARTPTS,aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,'
                       f'alimiter=limit={SFX_PEAK_LIMIT}:level=0:latency=1,volume={row["volume"]},'
                       f'adelay={row["global_at_ms"]}:all=1,apad=whole_dur={duration},atrim=duration={duration}[{label}]')
        sound_labels.append(f'[{label}]')
    filters.append(''.join(sound_labels)+f'amix=inputs={len(sound_labels)}:duration=longest:normalize=0:dropout_transition=0[sfx_combined]')
    voice=next((i for i,row in enumerate(records) if row['role']=='voice'),None)
    if voice is not None:
        filters.append(labels[voice]+'asplit=2[voice_mix][voice_key]');labels[voice]='[voice_mix]'
        filters.append('[sfx_combined][voice_key]sidechaincompress=threshold=0.01:ratio=12:attack=5:release=150:makeup=1[sfx_ducked]')
        labels.append('[sfx_ducked]')
    else:labels.append('[sfx_combined]')
