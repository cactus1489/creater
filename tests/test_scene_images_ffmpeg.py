"""Real image decoding and the existing offline Pipeline, opt-in only."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import wave
from unittest.mock import patch

from app.editor.local_reel import OUTPUT_ROOT
from app.editor.narration import prepare_narration
from app.image_generator.base import ImageRequest
from app.image_generator.mock_provider import MockImageProvider
from app.image_generator.scene_images import LocalImageProvider
from app.planner.reel_plan import JOBS_ROOT, create_plan, save_plan
from app.pipeline.runner import run, resume


@unittest.skipUnless(os.environ.get('SUNNY_TEST_FFMPEG'), 'Set SUNNY_TEST_FFMPEG for native image tests')
class NativeSceneImagesTests(unittest.TestCase):
    def setUp(self):
        jobs=tempfile.TemporaryDirectory(dir=JOBS_ROOT);out=tempfile.TemporaryDirectory(dir=OUTPUT_ROOT)
        self.addCleanup(jobs.cleanup);self.addCleanup(out.cleanup)
        self.root,self.out=Path(jobs.name),Path(out.name)
        self.ffmpeg=Path(os.environ['SUNNY_TEST_FFMPEG']);self.ffprobe=self.ffmpeg.with_name('ffprobe.exe' if os.name=='nt' else 'ffprobe')
        self.image=self.root/'MOCK.png';MockImageProvider().generate(ImageRequest(1,'',''),self.image)

    def test_real_jpeg_and_bmp_decode_and_preserve_original_bytes(self):
        for suffix in ('.jpg','.bmp'):
            target=self.root/('MOCK'+suffix)
            subprocess.run([str(self.ffmpeg),'-v','error','-nostdin','-n','-i',str(self.image),'-frames:v','1',str(target)],capture_output=True,timeout=60,check=True)
            before=(target.read_bytes(),target.stat().st_mtime_ns)
            evidence=LocalImageProvider().inspect(target,self.ffmpeg,self.ffprobe)
            self.assertEqual((evidence['width'],evidence['height']),(540,960))
            self.assertEqual(evidence['sha256'],hashlib.sha256(before[0]).hexdigest())
            self.assertEqual(before,(target.read_bytes(),target.stat().st_mtime_ns))

    @unittest.skipUnless(os.name=='nt' and os.environ.get('SUNNY_TEST_HEAMI')=='1','Set SUNNY_TEST_HEAMI=1 on Windows')
    def test_fixture_images_heami_effects_and_safe_layout_existing_pipeline(self):
        script=save_plan(create_plan('아침 챙겨 먹기',24),self.root/'script.json')
        prepared=prepare_narration(script,self.out/'narration')
        images=self.root/'images.json'
        images.write_text(json.dumps({'version':1,'asset_directory':str(self.root/'assets'),
              'scenes':[{'scene_id':i,'source':'fixture','file':str(self.image)} for i in range(1,6)]}),encoding='utf-8')
        sound=self.root/'MOCK_pop.wav'
        with wave.open(str(sound),'wb') as w:
            w.setparams((1,2,16000,0,'NONE','not compressed'));w.writeframes(b'\0\x10'*1600)
        effects=self.root/'effects.json'
        effects.write_text(json.dumps({'scenes':[{'scene_id':1,'animation':{'type':'zoom_in'},
            'sound_effects':[{'type':'pop','file':str(sound),'at_ms':0,'volume':.12}]}]}),encoding='utf-8')
        args={'ffmpeg':str(self.ffmpeg),'ffprobe':str(self.ffprobe),'audio_config':Path(prepared['audio_config']),
              'layout_config':'config/reels-layout.json','effects_config':effects,'image_config':images}
        with patch('app.pipeline.state_store.RUNS_ROOT',self.root/'runs'),patch('app.pipeline.state_store.RENDERS_ROOT',self.out/'runs'):
            result=run('fixture_native','아침 챙겨 먹기',24,**args)
            self.assertEqual(result['status'],'completed',result['error'])
            video=Path(result['final_video']);self.assertTrue(video.is_file())
            before={p:(hashlib.sha256(p.read_bytes()).hexdigest(),p.stat().st_mtime_ns) for base in (self.root,self.out) for p in base.rglob('*') if p.is_file()}
            self.assertEqual(run('fixture_native','아침 챙겨 먹기',24,**args)['status'],'completed')
            self.assertEqual(resume('fixture_native')['status'],'completed')
            self.assertEqual(before,{p:(hashlib.sha256(p.read_bytes()).hexdigest(),p.stat().st_mtime_ns) for p in before})
            metadata=json.loads((self.root/'runs/fixture_native/result.json').read_text(encoding='utf-8'))
            self.assertEqual((metadata['width'],metadata['height']),(1080,1920))
            self.assertEqual(metadata['frame_rate'],'30/1');self.assertEqual(metadata['video_duration_seconds'],24)
            self.assertEqual(metadata['audio_duration_seconds'],24);self.assertTrue(metadata['full_decode_passed'])
            review=json.loads((self.root/'runs/fixture_native/media/image-review.json').read_text(encoding='utf-8'))
            self.assertEqual({s['visual_style_id'] for s in review['scenes']},{'photorealistic_editorial'})
            self.assertEqual({s['image_source'] for s in review['scenes']},{'offline_fixture'})
            self.assertTrue((video.parent/'effects_manifest.json').is_file());self.assertTrue((video.parent/'subtitles.ass').is_file())


if __name__=='__main__':unittest.main()
