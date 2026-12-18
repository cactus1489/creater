"""Conservative local recommendations, manual precedence and review export."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import wave
from unittest.mock import patch

from app.editor import effects_recommender as r
from app.editor.scene_effects import normalize_effects,capture_effects
from app.planner.reel_plan import JOBS_ROOT,create_plan,save_plan


class RecommendationTests(unittest.TestCase):
    def setUp(self):
        self.plan=create_plan('아침 챙겨 먹기',24)
        for scene in self.plan['scenes']:scene['video_description']='정보를 설명하는 정적인 그림'
        self.temp=tempfile.TemporaryDirectory(dir=JOBS_ROOT);self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.sounds={}
        for kind in ('pop','whoosh','ding','impact','tap'):
            path=self.root/f'MOCK_{kind}.wav'
            with wave.open(str(path),'wb') as w:
                w.setparams((1,2,16000,0,'NONE','not compressed'));w.writeframes(b'\0\x10'*1600)
            self.sounds[kind]=path.relative_to(JOBS_ROOT.parent).as_posix()
        self.catalog={'version':1,'sounds':self.sounds}

    def first(self,visual,dialogue=None):
        self.plan['scenes'][0]['video_description']=visual
        if dialogue is not None:
            self.plan['scenes'][0]['narration']=dialogue;self.plan['hook']=dialogue
            self.plan['full_script']='\n'.join(s['narration'] for s in self.plan['scenes'])
        return r.recommend_effects(self.plan,sound_catalog=self.catalog)

    def test_eight_semantic_animation_rules(self):
        cases=[('새로운 컵이 화면에 등장한다','zoom_in'),('핵심 사실을 보여 주는 설명 카드','emphasis'),
               ('정보를 설명하는 그림','static'),('다음 장면으로 화면이 전환된다','fade_in'),
               ('컵이 화면에서 사라지는 장면','fade_out'),('컵이 아래에서 등장한다','slide_up'),
               ('컵이 위에서 내려오는 장면','slide_down'),('카메라가 멀어지며 전체 모습을 보여 준다','zoom_out')]
        for visual,expected in cases:
            with self.subTest(visual=visual):
                result=self.first(visual)
                self.assertEqual(result['effects_config']['scenes'][0]['animation']['type'],expected)

    def test_reveal_in_dialogue_can_recommend_emphasis(self):
        result=self.first('정적인 안내 그림','핵심은 작은 습관입니다.')
        self.assertEqual(result['effects_config']['scenes'][0]['animation']['type'],'emphasis')
        self.assertIn('핵심',result['review']['scenes'][0]['emphasis_words'])

    def test_unmatched_content_defaults_to_static_without_sound(self):
        result=self.first('창가 옆의 조용한 식탁')
        scene=result['effects_config']['scenes'][0]
        self.assertEqual(scene['animation'],{'type':'static','start_ms':0,'duration_ms':0})
        self.assertEqual(scene['sound_effects'],[])

    def test_negated_action_does_not_trigger_animation(self):
        for text in ('컵은 화면에서 사라지지 않는다','새로운 컵이 등장하지 않는다','줌 아웃 없음'):
            with self.subTest(text=text):
                result=self.first(text)
                self.assertEqual(result['effects_config']['scenes'][0]['animation']['type'],'static')
                self.assertEqual(result['effects_config']['scenes'][0]['sound_effects'],[])

    def test_figurative_dialogue_does_not_move_images(self):
        result=self.first('정적인 식탁 그림','걱정이 사라지는 아침이에요.')
        self.assertEqual(result['effects_config']['scenes'][0]['animation']['type'],'static')

    def test_direction_rule_has_priority_over_generic_entrance(self):
        result=self.first('새로운 컵이 아래에서 등장한다')
        scene=result['review']['scenes'][0]
        self.assertEqual(scene['recommendation']['animation']['type'],'slide_up')
        self.assertEqual(scene['animation_rule']['id'],'visual_slide_up')

    def test_five_sound_rules_only_use_existing_categories(self):
        for text,dialogue,kind in [('새로운 컵이 등장한다',None,'pop'),('다음 장면으로 화면이 전환된다',None,'whoosh'),
                                   ('정적인 설명 그림','핵심은 작은 습관입니다.','ding'),
                                   ('정적인 설명 그림','놀랍게도 반전이 있습니다.','impact'),
                                   ('손으로 버튼을 누르는 장면',None,'tap')]:
            with self.subTest(kind=kind):
                self.plan=create_plan('아침 챙겨 먹기',24)
                for scene in self.plan['scenes']:scene['video_description']='정보 설명 그림'
                result=self.first(text,dialogue)
                self.assertEqual(result['review']['scenes'][0]['recommendation']['sound_type'],kind)
                self.assertEqual(result['effects_config']['scenes'][0]['sound_effects'][0]['type'],kind)

    def test_no_catalog_records_suggestion_without_inventing_asset(self):
        self.plan['scenes'][0]['video_description']='새로운 컵이 등장한다'
        result=r.recommend_effects(self.plan)
        scene=result['review']['scenes'][0]
        self.assertEqual(scene['recommendation']['sound_type'],'pop')
        self.assertEqual(scene['sound_status'],'unavailable_no_catalog')
        self.assertEqual(result['effects_config']['scenes'][0]['sound_effects'],[])

    def test_one_automatic_sound_per_scene_and_two_per_video(self):
        for scene in self.plan['scenes']:scene['video_description']='새로운 컵이 아래에서 등장하고 버튼을 누른다'
        result=r.recommend_effects(self.plan,sound_catalog=self.catalog)
        counts=[len(s['sound_effects']) for s in result['effects_config']['scenes']]
        self.assertEqual(counts,[1,1,0,0,0])
        self.assertEqual(result['review']['scenes'][2]['sound_status'],'suppressed_auto_budget')

    def test_manual_static_and_explicit_empty_sound_win(self):
        self.plan['scenes'][0]['video_description']='새로운 컵이 아래에서 등장한다'
        manual={'scenes':[{'scene_id':1,'animation':{'type':'static'},'sound_effects':[]}]}
        result=r.recommend_effects(self.plan,sound_catalog=self.catalog,manual=manual)
        self.assertEqual(result['effects_config']['scenes'][0]['animation']['type'],'static')
        self.assertEqual(result['effects_config']['scenes'][0]['sound_effects'],[])
        row=result['review']['scenes'][0]
        self.assertEqual(row['recommendation']['animation']['type'],'slide_up')
        self.assertEqual(row['provenance'],{'animation':'manual','sound_effects':'manual'})

    def test_manual_timing_and_sound_values_are_preserved(self):
        cue={'type':'ding','file':self.sounds['ding'],'at_ms':777,'volume':.2}
        manual={'scenes':[{'scene_id':2,'animation':{'type':'fade_out','start_ms':1000,'duration_ms':500},'sound_effects':[cue]}]}
        result=r.recommend_effects(self.plan,manual=manual)
        scene=result['effects_config']['scenes'][1]
        self.assertEqual(scene['animation'],manual['scenes'][0]['animation'])
        self.assertEqual(scene['sound_effects'],[cue])

    def test_manual_animation_does_not_implicitly_erase_auto_sound(self):
        self.plan['scenes'][0]['video_description']='새로운 컵이 등장한다'
        result=r.recommend_effects(self.plan,sound_catalog=self.catalog,manual={'scenes':[{'scene_id':1,'animation':{'type':'zoom_out'}}]})
        self.assertEqual(result['effects_config']['scenes'][0]['animation']['type'],'zoom_out')
        self.assertEqual(len(result['effects_config']['scenes'][0]['sound_effects']),1)

    def test_manual_sound_count_reduces_automatic_budget(self):
        for scene in self.plan['scenes']:scene['video_description']='새로운 컵이 등장한다'
        manual={'scenes':[{'scene_id':5,'sound_effects':[{'type':'tap','file':self.sounds['tap'],'at_ms':100,'volume':.1}]}]}
        result=r.recommend_effects(self.plan,sound_catalog=self.catalog,manual=manual)
        self.assertEqual([len(s['sound_effects']) for s in result['effects_config']['scenes']],[1,0,0,0,1])

    def test_invalid_manual_is_rejected_by_existing_contract(self):
        for manual in ({'version':2},{'extra':1},{'scenes':[{'scene_id':1,'extra':0}]},
                       {'scenes':[{'scene_id':1,'animation':{'type':'script_eval'}}]},
                       {'scenes':[{'scene_id':1,'animation':{'type':'zoom_in','start_ms':2999,'duration_ms':100}}]}):
            with self.subTest(manual=manual),self.assertRaises(ValueError):r.recommend_effects(self.plan,manual=manual)

    def test_invalid_catalog_and_private_paths_are_rejected(self):
        for catalog in ({'version':2,'sounds':{}},{'version':1,'sounds':{'clap':self.sounds['pop']}},
                        {'version':1,'sounds':{'pop':'https://invalid.invalid/a.wav'}},
                        {'version':1,'sounds':{'pop':'assets/voice/private.wav'}},
                        {'version':1,'sounds':{'pop':'jobs/missing_sfx.wav'}},{'sounds':{},'extra':1}):
            with self.subTest(catalog=catalog),self.assertRaises(ValueError):r.recommend_effects(self.plan,sound_catalog=catalog)

    def test_bad_plan_and_duplicate_scene_ids_rejected(self):
        for plan in ([],{}, {**self.plan,'scenes':self.plan['scenes'][:-1]}):
            with self.assertRaises(ValueError):r.recommend_effects(plan)
        plan=copy.deepcopy(self.plan);plan['scenes'][1]['id']=1
        with self.assertRaises(ValueError):r.recommend_effects(plan)

    def test_results_are_deterministic_and_inputs_unchanged(self):
        self.plan['scenes'][0]['video_description']='아래에서 컵이 등장한다'
        before=copy.deepcopy((self.plan,self.catalog))
        result=r.recommend_effects(self.plan,sound_catalog=self.catalog)
        self.assertEqual(result,r.recommend_effects(self.plan,sound_catalog=self.catalog))
        self.assertEqual(before,(self.plan,self.catalog))

    def test_analysis_and_reasoning_do_not_pollute_effects_schema(self):
        result=self.first('새로운 컵이 등장한다')
        normalized=normalize_effects(result['effects_config'],self.plan)
        self.assertEqual(len(normalized['scenes']),5)
        row=result['review']['scenes'][0]
        for key in ('core_topic','mood','emphasis_words','image_role','dialogue','image_description','animation_rule','recommendation','applied','provenance'):
            self.assertIn(key,row)
        self.assertEqual(row['dialogue'],self.plan['scenes'][0]['narration'])
        self.assertEqual(row['image_description'],self.plan['scenes'][0]['video_description'])
        self.assertEqual(set(result['effects_config']),{'version','scenes'})
        self.assertTrue(result['review']['requires_human_review'])
        self.assertFalse(result['review']['render_executed'])

    def test_review_text_contains_dialogue_effects_and_rule_reasons(self):
        result=self.first('새로운 컵이 등장한다')
        text=r.review_markdown(result['review'])
        self.assertIn('아침, 또 거르셨나요?',text);self.assertIn('zoom_in',text)
        self.assertIn('visual_entrance',text);self.assertIn('새로운 컵이 등장',text)

    def test_pure_recommendation_never_calls_network_pipeline_or_browser(self):
        with patch('socket.socket',side_effect=AssertionError('NETWORK_FORBIDDEN')),patch('app.pipeline.runner.run',side_effect=AssertionError('NO_RENDER')):
            result=r.recommend_effects(self.plan)
        self.assertFalse(result['review']['render_executed'])


class ExportTests(unittest.TestCase):
    setUp=RecommendationTests.setUp

    def export(self):
        script=self.root/'script.json'
        if not script.exists():save_plan(self.plan,script)
        return r.save_recommendations(script,self.root/'review')

    def test_export_validates_and_reuses_identical_bundle(self):
        result=self.export();root=Path(result['effects_config']).parent
        before={p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in root.iterdir()}
        self.assertEqual(result,self.export())
        self.assertEqual(before,{p.name:(p.read_bytes(),p.stat().st_mtime_ns) for p in root.iterdir()})
        review=json.loads((root/'review.json').read_text(encoding='utf-8'))
        self.assertEqual(review['effects_sha256'],hashlib.sha256((root/'effects.auto.json').read_bytes()).hexdigest())

    def test_manual_edit_is_preserved_and_regeneration_refused(self):
        result=self.export();path=Path(result['effects_config']);path.write_bytes(b'{"scenes":[]}')
        with self.assertRaisesRegex(ValueError,'OUTPUT_CHANGED'):self.export()
        self.assertEqual(path.read_bytes(),b'{"scenes":[]}')

    def test_partial_bundle_is_not_overwritten(self):
        root=self.root/'review';root.mkdir();(root/'partial').write_bytes(b'keep')
        with self.assertRaisesRegex(ValueError,'OUTPUT_INCOMPLETE'):self.export()
        self.assertEqual((root/'partial').read_bytes(),b'keep')

    def test_output_escape_and_private_input_refused(self):
        for value in ('../outside','assets/voice/output','jobs/browser_profiles/export'):
            with self.assertRaises(ValueError):r.save_recommendations(self.root/'script.json',value)

    def test_duplicate_json_fields_rejected(self):
        script=self.root/'bad.json';script.write_bytes(b'{"version":1,"version":1}')
        with self.assertRaisesRegex(ValueError,'DUPLICATE_FIELD'):r.save_recommendations(script,self.root/'review')


if __name__=='__main__':unittest.main()
