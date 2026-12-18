"""Conservative, reviewable local rules; never renders or sends data anywhere."""
import argparse
import copy
import hashlib
import html
import json
from pathlib import Path
import re
import tempfile

from app.editor.local_reel import PROJECT_ROOT
from app.editor.scene_effects import SOUND_TYPES, _sound_path, normalize_effects, capture_effects
from app.planner.reel_plan import validate_plan

RULES = (
    ('visual_slide_up', 'slide_up', r'아래에서.{0,20}(?:등장|올라|나타)', 'visual', '아래에서 등장하는 대상'),
    ('visual_slide_down', 'slide_down', r'위에서.{0,20}(?:등장|내려|나타)', 'visual', '위에서 내려오는 대상'),
    ('visual_exit', 'fade_out', r'(?:화면에서|컵|물체|대상|캐릭터|인물|이미지|아이콘|제품).{0,16}(?:사라지|사라짐|퇴장)|페이드\s*아웃', 'visual', '시각 대상의 퇴장'),
    ('visual_overview', 'zoom_out', r'전체\s*(?:모습|장면|풍경)|시야.{0,10}넓|줌\s*아웃|카메라.{0,10}멀어', 'visual', '전체 모습을 보여 주는 구도'),
    ('visual_entrance', 'zoom_in', r'(?:새로운|새로|처음|화면에|컵이|대상이).{0,20}(?:등장(?!인물)|나타)|(?:식탁|책상|테이블|화면).{0,16}(?:놓는|놓이|올려놓)|줌\s*인|클로즈업', 'visual', '새 대상 또는 명시적인 근접 구도'),
    ('fact_reveal', 'emphasis', r'핵심\s*(?:사실|은)|중요한\s*사실|반드시\s*기억|기억하세요|주목하세요|놀랍게도|반전', 'both', '명시적으로 강조하는 사실'),
    ('visual_transition', 'fade_in', r'다음\s*(?:장면|내용)|화면.{0,10}전환|장면.{0,10}전환', 'visual', '명시적인 장면 전환'),
)


def _match(pattern, text):
    for match in re.finditer(pattern, text):
        context = text[match.start():match.end()+18].split('.')[0]
        if re.search(r'(?:하지|지|되지)\s*않|없음|금지|아닌', context):
            continue
        return match.group()
    return None


def _external(settings):
    return {'version': 1, 'scenes': [{k: copy.deepcopy(s[k]) for k in ('scene_id', 'animation', 'sound_effects')} for s in settings['scenes']]}


def recommend_effects(plan, *, sound_catalog=None, manual=None):
    """Return separate strict effects_config and review; no speech timing inferred."""
    if not isinstance(plan, dict):
        raise ValueError('RECOMMENDATION_PLAN_INVALID')
    validate_plan(plan)
    catalog = sound_catalog if sound_catalog is not None else {'version': 1, 'sounds': {}}
    if (not isinstance(catalog, dict) or set(catalog) != {'version', 'sounds'}
            or type(catalog['version']) is not int or catalog['version'] != 1
            or not isinstance(catalog['sounds'], dict) or set(catalog['sounds']) - SOUND_TYPES):
        raise ValueError('SOUND_CATALOG_INVALID')
    sounds = {k: _sound_path(v, exists=True).relative_to(PROJECT_ROOT).as_posix() for k, v in catalog['sounds'].items()}
    manual = manual if manual is not None else {'scenes': []}
    normalized_manual = normalize_effects(manual, plan)
    supplied = {s['scene_id']: s for s in manual.get('scenes', [])}
    manual_rows = {s['scene_id']: s for s in normalized_manual['scenes']}
    budget = max(0, 2 - sum(len(s.get('sound_effects', [])) for s in supplied.values()))
    rows, review = [], []
    for scene in plan['scenes']:
        visual, dialogue = scene['video_description'], scene['narration']
        animation, rule = 'static', {'id': 'default_static', 'field': 'none', 'matched_text': '', 'reason': '명확한 시각 동작 근거 없음'}
        for rule_id, kind, pattern, field, reason in RULES:
            sources = [('video_description', visual)] if field == 'visual' else [('narration', dialogue), ('video_description', visual)]
            found = next(((name, m) for name, text in sources if (m := _match(pattern, text))), None)
            if found:
                animation = kind
                rule = {'id': rule_id, 'field': found[0], 'matched_text': found[1], 'reason': reason}
                break
        length = scene['duration_seconds'] * 1000
        duration = 0 if animation == 'static' else min(length, 300 if animation == 'emphasis' else 1200 if animation.startswith('zoom') else 900)
        auto = {'type': animation, 'start_ms': 0, 'duration_ms': duration}
        sound, sound_reason = None, '명확한 효과음 근거 없음'
        if _match(r'놀랍게도|반전|깜짝\s*공개', dialogue + '\n' + visual):
            sound, sound_reason = 'impact', '명시적인 반전 공개'
        elif rule['id'] in ('visual_slide_up', 'visual_slide_down') or (rule['id'] == 'visual_entrance' and _match(r'등장(?!인물)|나타|놓는|놓이|올려놓', visual)):
            sound, sound_reason = 'pop', '대상의 등장 또는 배치'
        elif rule['id'] in ('visual_transition', 'visual_exit'):
            sound, sound_reason = 'whoosh', '명시적인 전환 또는 퇴장'
        elif rule['id'] == 'fact_reveal':
            sound, sound_reason = 'ding', '핵심 사실 강조'
        elif _match(r'(?:손|버튼|물체).{0,15}(?:누르|두드|클릭|톡)', visual):
            sound, sound_reason = 'tap', '명시적인 물체 접촉'
        explicit = supplied.get(scene['id'], {})
        applied_animation = manual_rows[scene['id']]['animation'] if 'animation' in explicit else auto
        cues, status = [], 'not_needed'
        if 'sound_effects' in explicit:
            cues, status = manual_rows[scene['id']]['sound_effects'], 'manual'
        elif sound:
            if sound not in sounds:
                status = 'unavailable_no_catalog'
            elif not budget:
                status = 'suppressed_auto_budget'
            else:
                cues = [{'type': sound, 'file': sounds[sound], 'at_ms': 0, 'volume': .12}]
                budget -= 1
                status = 'applied'
        for cue in cues:
            _sound_path(cue['file'], exists=True)
        row = {'scene_id': scene['id'], 'animation': copy.deepcopy(applied_animation), 'sound_effects': copy.deepcopy(cues)}
        rows.append(row)
        topic = next((label for label, pattern in (('식사', r'아침|식사|메뉴|한 끼'), ('수분', r'물\s|수분'), ('움직임', r'걷|운동|스트레칭'), ('수면', r'잠|수면')) if re.search(pattern, dialogue)), plan['topic'])
        review.append({'scene_id': scene['id'], 'dialogue': dialogue, 'image_description': visual,
                       'core_topic': topic, 'mood': '질문' if '?' in dialogue else '중립적 설명',
                       'emphasis_words': list(dict.fromkeys(re.findall(r'핵심|중요|반전|\d+(?:분|초|회|개)', dialogue))),
                       'image_role': rule['reason'] if animation != 'static' else '대사 설명 보조',
                       'animation_rule': rule, 'recommendation': {'animation': auto, 'sound_type': sound, 'sound_reason': sound_reason},
                       'applied': copy.deepcopy(row), 'sound_status': status,
                       'provenance': {'animation': 'manual' if 'animation' in explicit else 'automatic', 'sound_effects': 'manual' if 'sound_effects' in explicit else 'automatic'}})
    effects = _external(normalize_effects({'version': 1, 'scenes': rows}, plan))
    return {'effects_config': effects, 'review': {'version': 1, 'ruleset_version': 1, 'requires_human_review': True,
                                                 'render_executed': False, 'scenes': review}}


def review_markdown(review):
    def esc(value):
        return html.escape(str(value)).replace('|', '&#124;').replace('\n', '<br>')
    lines = ['# 로컬 규칙 기반 연출 검수', '', '자동 추천이며 발화 정렬이나 실행 승인이 아닙니다. 렌더링 전에 확인하세요.', '',
             '| 장면 | 대사 | 이미지 설명 | 주제 / 분위기 / 강조어 | 적용 애니메이션 / 효과음 | 선택 근거 / 출처 |',
             '|---|---|---|---|---|---|']
    for s in review['scenes']:
        effect = s['applied']['animation']['type'] + ' / ' + ', '.join(c['type'] for c in s['applied']['sound_effects'])
        rule = s['animation_rule']
        values = [s['scene_id'], s['dialogue'], s['image_description'], f"{s['core_topic']} / {s['mood']} / {s['emphasis_words']}", effect,
                  f"{rule['id']}: {rule['reason']} ({rule['matched_text']}); {s['provenance']}; {s['sound_status']}"]
        lines.append('| ' + ' | '.join(map(esc, values)) + ' |')
    return '\n'.join(lines) + '\n'


def _json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + '\n').encode('utf-8')


def _path(value, *, output=False):
    from app.editor.narration import _safe
    path = Path(value)
    path = path if path.is_absolute() else PROJECT_ROOT / path
    _safe(path, PROJECT_ROOT)
    parts = path.relative_to(PROJECT_ROOT).parts
    if not parts or parts[0].lower() not in (('jobs', 'output') if output else ('jobs', 'output', 'config')) or tuple(p.lower() for p in parts[:2]) == ('jobs', 'browser_profiles'):
        raise ValueError('RECOMMENDATION_PATH_INVALID')
    return path


def _read(path):
    from app.editor.narration import _safe
    _safe(path, PROJECT_ROOT, file=True)
    def pairs(items):
        result = {}
        for k, v in items:
            if k in result:
                raise ValueError('JSON_DUPLICATE_FIELD')
            result[k] = v
        return result
    raw = path.read_bytes()
    return json.loads(raw.decode('utf-8'), object_pairs_hook=pairs, parse_constant=lambda _: (_ for _ in ()).throw(ValueError('JSON_INVALID'))), raw


def save_recommendations(script, output_dir, *, sound_catalog=None, manual_effects=None, ffprobe='ffprobe'):
    """Publish an immutable review bundle; edited effects can go to Pipeline directly.

    No audio is synthesized. Existing capture_effects validates selected local audio.
    A failed/incomplete export is never silently replaced on a later invocation.
    """
    script, root = _path(script), _path(output_dir, output=True)
    plan, raw = _read(script)
    evidence = {'script': {'path': script.relative_to(PROJECT_ROOT).as_posix(), 'sha256': hashlib.sha256(raw).hexdigest()}}
    values = {}
    for name, value in [('sound_catalog', sound_catalog), ('manual', manual_effects)]:
        if value is not None:
            path = _path(value)
            values[name], raw = _read(path)
            evidence[name] = {'path': path.relative_to(PROJECT_ROOT).as_posix(), 'sha256': hashlib.sha256(raw).hexdigest()}
    result = recommend_effects(plan, **values)
    root.parent.mkdir(parents=True, exist_ok=True)
    # Validate with the existing strict settings/audio probe before publishing.
    with tempfile.TemporaryDirectory(dir=root.parent, prefix='recommend_validate_') as temp:
        candidate = Path(temp) / 'effects.json'
        candidate.write_bytes(_json_bytes(result['effects_config']))
        binding = capture_effects(candidate, plan, ffprobe)
    result['review']['sources'] = evidence
    result['review']['sound_inputs'] = binding['inputs']
    effect_bytes = _json_bytes(result['effects_config'])
    result['review']['effects_sha256'] = hashlib.sha256(effect_bytes).hexdigest()
    files = {'effects.auto.json': effect_bytes, 'review.json': _json_bytes(result['review']),
             'review.md': review_markdown(result['review']).encode('utf-8')}
    if root.exists():
        if not root.is_dir() or set(p.name for p in root.iterdir()) != set(files):
            raise ValueError('RECOMMENDATION_OUTPUT_INCOMPLETE')
        for name, expected in files.items():
            if _read_file(root / name) != expected:
                raise ValueError('RECOMMENDATION_OUTPUT_CHANGED')
    else:
        root.mkdir()
        for name, data in files.items():
            with (root / name).open('xb') as stream:
                stream.write(data)
    return {'status': 'review_required', 'render_executed': False,
            'effects_config': str(root / 'effects.auto.json'), 'review_json': str(root / 'review.json'), 'review_markdown': str(root / 'review.md')}


def _read_file(path):
    from app.editor.narration import _safe
    _safe(path, PROJECT_ROOT, file=True)
    return path.read_bytes()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--script', required=True)
    parser.add_argument('--output-dir', required=True)
    parser.add_argument('--sound-catalog')
    parser.add_argument('--manual-effects')
    parser.add_argument('--ffprobe', default='ffprobe')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    result = save_recommendations(args.script, args.output_dir, sound_catalog=args.sound_catalog, manual_effects=args.manual_effects, ffprobe=args.ffprobe)
    if not args.json:
        print(Path(result['review_markdown']).read_text(encoding='utf-8'))
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
