"""Scene effects contracts and original Pipeline recovery; synthetic files only."""
import copy
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
import wave
from unittest.mock import patch
from contextlib import redirect_stdout

from app.editor import scene_effects as e
from app.editor.audio import AudioSettings,audio_arguments
from app.editor.layout import ReelLayout,media_filter
from app.planner.reel_plan import JOBS_ROOT,create_plan


def write_tone(path):
    with wave.open(str(path),'wb') as w:
        w.setparams((1,2,16000,0,'NONE','not compressed'))
        w.writeframes(b'\x00\x10'*1600)


class EffectsTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir=JOBS_ROOT);self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.plan=create_plan('아침 챙겨 먹기',24)
        self.config=self.root/'effects.json';self.sound=self.root/'MOCK_pop.wav';write_tone(self.sound)
        self.file=self.sound.relative_to(JOBS_ROOT.parent).as_posix()

    def document(self,animation=None,sounds=None):
        return {'version':1,'scenes':[{'scene_id':1,'animation':animation or {'type':'static','start_ms':0,'duration_ms':0},'sound_effects':sounds or []}]}

    def sound_spec(self,**values):
        return {'type':'pop','file':self.file,'at_ms':800,'volume':0.25,**values}

    def capture(self,document):
        self.config.write_text(json.dumps(document),encoding='utf-8')
        with patch('app.editor.audio.run_tool',return_value=json.dumps({'streams':[{'codec_type':'audio','duration':'0.1'}]})):
            return e.capture_effects(self.config,self.plan,Path('ffprobe'))

    def test_empty_settings_default_to_static(self):
        settings=e.normalize_effects({},self.plan)
        self.assertEqual(len(settings['scenes']),5)
        self.assertTrue(all(s['animation']['type']=='static' and not s['sound_effects'] for s in settings['scenes']))

    def test_all_eight_animation_types_are_explicitly_supported(self):
        self.assertEqual(e.ANIMATION_TYPES,{'static','zoom_in','zoom_out','fade_in','fade_out','slide_up','slide_down','emphasis'})
        for kind in e.ANIMATION_TYPES-{'static'}:
            settings=e.normalize_effects(self.document({'type':kind,'start_ms':200,'duration_ms':1200}),self.plan)
            self.assertEqual(settings['scenes'][0]['animation']['type'],kind)

    def test_unknown_fields_types_and_duplicate_ids_rejected(self):
        base=self.document()
        bad=[{'oops':1},{'version':True},{'version':2},self.document({'type':'eval','start_ms':0,'duration_ms':1000}),
             self.document({'type':'zoom_in','start_ms':False,'duration_ms':1000}),self.document({'type':'zoom_in','duration_ms':1000,'expression':'bad'})]
        duplicate=copy.deepcopy(base);duplicate['scenes']*=2;bad.append(duplicate)
        missing=copy.deepcopy(base);missing['scenes'][0]['scene_id']=999;bad.append(missing)
        for doc in bad:
            with self.subTest(doc=doc),self.assertRaises(ValueError):e.normalize_effects(doc,self.plan)

    def test_animation_time_window_and_static_contract(self):
        for animation in ({'type':'zoom_in','start_ms':2500,'duration_ms':600},
                          {'type':'zoom_out','start_ms':0,'duration_ms':0},
                          {'type':'fade_in','start_ms':-1,'duration_ms':100},
                          {'type':'static','start_ms':0,'duration_ms':1}):
            with self.assertRaises(ValueError):e.normalize_effects(self.document(animation),self.plan)

    def test_static_filter_is_byte_identical_to_existing_layout_filter(self):
        self.assertEqual(e.animation_filter(ReelLayout(),{'type':'static','start_ms':0,'duration_ms':0}),media_filter(ReelLayout()))

    def test_animation_requires_local_viewport_and_fixed_numeric_expressions(self):
        for kind in e.ANIMATION_TYPES-{'static'}:
            value=e.animation_filter(ReelLayout(),{'type':kind,'start_ms':200,'duration_ms':1000})
            self.assertIn('pad=1080:1920:64:500',value)
            self.assertNotIn('crop=1080',value)

    def test_sound_volume_type_and_timing_validation(self):
        for values in ({'volume':0.251},{'volume':True},{'volume':-1},{'volume':float('nan')},
                       {'at_ms':3000},{'at_ms':-1},{'type':'speech'},{'extra':1}):
            with self.subTest(values=values),self.assertRaises(ValueError):
                e.normalize_effects(self.document(sounds=[self.sound_spec(**values)]),self.plan)

    def test_sound_path_and_user_voice_are_rejected_before_probe(self):
        for name in ('../outside.wav','https://invalid.invalid/pop.wav',r'\\server\share\pop.wav','assets/voice/private.wav'):
            self.config.write_text(json.dumps(self.document(sounds=[self.sound_spec(file=name)])))
            with patch('app.editor.audio.run_tool',side_effect=AssertionError('NO_PROBE')):
                with self.assertRaises(ValueError):e.capture_effects(self.config,self.plan,Path('ffprobe'))

    def test_missing_sound_has_explicit_error(self):
        with self.assertRaisesRegex(ValueError,'SFX_FILE_MISSING'):
            self.capture(self.document(sounds=[self.sound_spec(file=self.file.replace('MOCK_pop','missing'))]))

    def test_corrupt_sound_probe_has_explicit_error(self):
        self.config.write_text(json.dumps(self.document(sounds=[self.sound_spec()])))
        with patch('app.editor.audio.run_tool',side_effect=RuntimeError('invalid wave')):
            with self.assertRaisesRegex(ValueError,'SFX_AUDIO_INVALID'):
                e.capture_effects(self.config,self.plan,Path('ffprobe'))

    def test_sound_hash_global_time_and_binding(self):
        doc={'scenes':[{'scene_id':2,'sound_effects':[self.sound_spec(at_ms=800)]}]}
        binding=self.capture(doc);row=binding['inputs'][0]
        self.assertEqual(row['global_at_ms'],3800)
        self.assertEqual(row['sha256'],hashlib.sha256(self.sound.read_bytes()).hexdigest())
        e.validate_effects_binding(binding)

    def test_sound_tail_and_overlapping_volume_budget(self):
        with self.assertRaisesRegex(ValueError,'SFX_DURATION_EXCEEDS_SCENE'):
            self.capture(self.document(sounds=[self.sound_spec(at_ms=2950)]))
        with self.assertRaisesRegex(ValueError,'SFX_OVERLAP_VOLUME_EXCEEDED'):
            self.capture(self.document(sounds=[self.sound_spec(),self.sound_spec(at_ms=850)]))

    def test_changed_sound_rejected_before_reprobe(self):
        binding=self.capture(self.document(sounds=[self.sound_spec()]))
        self.sound.write_bytes(b'changed')
        with patch('app.editor.audio.run_tool',side_effect=AssertionError('NO_REPROBE')):
            with self.assertRaisesRegex(ValueError,'PIPELINE_EFFECTS_INPUT_CHANGED'):
                e.capture_effects(self.config,self.plan,Path('ffprobe'),expected=binding)

    def test_changed_config_and_duplicate_json_keys_fail_closed(self):
        binding=self.capture({})
        self.config.write_text('{"scenes":[]}')
        with self.assertRaises(ValueError):e.capture_effects(self.config,self.plan,Path('ffprobe'),expected=binding)
        self.config.write_text('{"version":1,"version":1}')
        with self.assertRaises(ValueError):e.capture_effects(self.config,self.plan,Path('ffprobe'))

    def test_audio_mixer_delays_sfx_and_ducks_it_against_voice(self):
        binding=self.capture(self.document(sounds=[self.sound_spec()]))
        voice=[{'role':'voice','path':str(self.sound),'duration_seconds':24,'sha256':'a'*64}]
        before=audio_arguments(voice,AudioSettings(),24)
        inputs,options=audio_arguments(voice,AudioSettings(),24,sound_effects=binding['inputs'])
        graph=options[options.index('-filter_complex')+1]
        self.assertIn('adelay=800:all=1',graph)
        self.assertIn('sidechaincompress=',graph)
        self.assertIn('limit=0.12:level=0',graph)
        self.assertNotIn('atempo',graph)
        self.assertEqual(before,audio_arguments(voice,AudioSettings(),24,sound_effects=[]))
        self.assertEqual(inputs.count('-i'),2)

    def test_sfx_only_mix_and_legacy_silence(self):
        binding=self.capture(self.document(sounds=[self.sound_spec()]))
        self.assertEqual(audio_arguments([],AudioSettings(),24),([],['-an']))
        _,options=audio_arguments([],AudioSettings(),24,sound_effects=binding['inputs'])
        self.assertIn('[mixed_audio]',options)

    def test_pipeline_cli_exposes_safe_sound_error_code(self):
        from app.pipeline.__main__ import main
        output=io.StringIO()
        with patch('app.pipeline.__main__.run',side_effect=ValueError('SFX_FILE_MISSING')),redirect_stdout(output):
            status=main(['run','--run-id','bad_sound','--topic','아침','--effects-config','missing.json','--json'])
        self.assertEqual(status,1)
        self.assertEqual(json.loads(output.getvalue())['error'],'SFX_FILE_MISSING')

    def test_all_five_local_sound_categories(self):
        self.assertEqual(e.SOUND_TYPES,{'pop','whoosh','ding','impact','tap'})
        for kind in e.SOUND_TYPES:
            binding=self.capture(self.document(sounds=[self.sound_spec(type=kind)]))
            self.assertEqual(binding['inputs'][0]['type'],kind)

    def test_no_image_preserves_fallback_and_reports_skipped_animation(self):
        binding=self.capture(self.document({'type':'slide_up','start_ms':0,'duration_ms':1000}))
        media=[{'scene_id':i,'type':'color','duration_seconds':s['duration_seconds']} for i,s in enumerate(self.plan['scenes'],1)]
        proof=e.effects_manifest(self.plan,media,binding)
        self.assertEqual(proof['scenes'][0]['animation_status'],'skipped_no_image')
        self.assertIsNone(proof['scenes'][0]['filter'])

    def test_manifest_rejects_missing_or_mismatched_media_rows(self):
        binding=self.capture({})
        media=[{'scene_id':s['id'],'type':'color','duration_seconds':s['duration_seconds']} for s in self.plan['scenes']]
        for rows in (media[:-1],[{**row,'scene_id':99} for row in media]):
            with self.assertRaisesRegex(ValueError,'EFFECTS_MEDIA_MISMATCH'):
                e.effects_manifest(self.plan,rows,binding)


class EffectsPipelineTests(unittest.TestCase):
    def setUp(self):
        import test_reel_pipeline as fixtures
        fixtures.PipelineTests.setUp(self)
        temp=tempfile.TemporaryDirectory(dir=JOBS_ROOT);self.addCleanup(temp.cleanup)
        self.config=Path(temp.name)/'effects.json';self.config.write_text('{}')
        from app.pipeline import stages
        old=stages.render_script.side_effect
        def render(*args,**kwargs):
            result=old(*args,**kwargs)
            effects=kwargs.get('effects')
            if effects is not None:
                from app.pipeline.state_store import publish_json
                folder=kwargs['job_dir'];plan=json.loads(Path(args[0]).read_text(encoding='utf-8'))
                media=json.loads((folder/'media_manifest.json').read_text(encoding='utf-8'))['scenes']
                publish_json(folder/'effects_manifest.json',e.effects_manifest(plan,media,effects,kwargs.get('layout')))
            return result
        stages.render_script.side_effect=render

    def start(self):
        from app.pipeline.runner import run
        return run('effects','아침 챙겨 먹기',24,ffmpeg=sys.executable,ffprobe=sys.executable,effects_config=self.config)

    def test_repeat_and_resume_keep_all_result_bytes_and_mtimes(self):
        from app.pipeline.runner import resume
        from app.pipeline.state_store import PipelineStore
        result=self.start();self.assertEqual(result['status'],'completed',result)
        store=PipelineStore('effects')
        paths=[p for folder in (store.root,store.output) for p in folder.rglob('*') if p.is_file()]
        before={p:(p.read_bytes(),p.stat().st_mtime_ns) for p in paths}
        self.assertEqual(self.start()['status'],'completed');self.assertEqual(resume('effects')['status'],'completed')
        self.assertEqual(before,{p:(p.read_bytes(),p.stat().st_mtime_ns) for p in paths})

    def test_changed_effects_block_resume_and_preserve_video(self):
        from app.pipeline.runner import resume
        result=self.start();self.assertEqual(result['status'],'completed',result)
        video=Path(result['final_video']);before=video.read_bytes();self.config.write_text('{"scenes":[]}')
        self.assertEqual(resume('effects')['status'],'blocked');self.assertEqual(video.read_bytes(),before)
        with self.assertRaises(ValueError):self.start()

    def test_manifest_tampering_is_not_adopted(self):
        from app.pipeline.runner import resume
        result=self.start();self.assertEqual(result['status'],'completed',result)
        video=Path(result['final_video']);before=video.read_bytes()
        (video.parent/'effects_manifest.json').write_text('{}')
        self.assertEqual(resume('effects')['status'],'blocked');self.assertEqual(video.read_bytes(),before)

    def test_nonstatic_without_layout_is_rejected_before_state_creation(self):
        from app.pipeline.state_store import PipelineStore
        self.config.write_text(json.dumps({'scenes':[{'scene_id':1,'animation':{'type':'zoom_in'}}]}))
        with self.assertRaisesRegex(ValueError,'ANIMATION_LAYOUT_REQUIRED'):self.start()
        self.assertFalse(PipelineStore('effects').path.exists())

    def test_sfx_only_pipeline_has_audio_validation_and_preserves_completed_result(self):
        from app.pipeline import stages
        from app.pipeline.runner import resume
        sound=self.config.parent/'MOCK_ding.wav';write_tone(sound)
        self.config.write_text(json.dumps({'scenes':[{'scene_id':1,'sound_effects':[{
            'type':'ding','file':sound.relative_to(JOBS_ROOT.parent).as_posix(),'at_ms':800,'volume':0.2}]}]}))
        stages.verify_video.return_value={'audio':True,'audio_codec':'aac','duration_seconds':24,'full_decode_passed':True}
        probe=json.dumps({'streams':[{'codec_type':'audio','duration':'0.1'}]})
        with patch('app.editor.audio.run_tool',return_value=probe):
            result=self.start();self.assertEqual(result['status'],'completed',result)
            self.assertTrue(result['audio']);self.assertTrue(result['audio_validation']['audio'])
            self.assertEqual(resume('effects')['status'],'completed')
            video=Path(result['final_video']);before=video.read_bytes()
            sound.write_bytes(b'changed sound')
            self.assertEqual(resume('effects')['status'],'blocked');self.assertEqual(video.read_bytes(),before)


if __name__=='__main__':unittest.main()
