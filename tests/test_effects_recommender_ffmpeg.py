"""Opt-in real offline rendering of recommended cues, no private media."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest

from app.editor.effects_recommender import save_recommendations
from app.editor.layout import ReelLayout
from app.editor.local_reel import OUTPUT_ROOT
from app.editor.narration import prepare_narration, validate_manifest
from app.editor.script_reel import render_script
from app.planner.reel_plan import JOBS_ROOT, create_plan, save_plan


@unittest.skipUnless(os.environ.get('SUNNY_TEST_FFMPEG') and os.environ.get('SUNNY_TEST_HEAMI') == '1' and os.name == 'nt', 'Requires opt-in FFmpeg and Windows Heami')
class NativeRecommendationTests(unittest.TestCase):
    def test_recommended_cues_render_with_heami_and_preserve_inputs(self):
        with tempfile.TemporaryDirectory(dir=JOBS_ROOT) as jobs, tempfile.TemporaryDirectory(dir=OUTPUT_ROOT) as out:
            jobs, out = Path(jobs), Path(out)
            image=jobs/'MOCK_shape.ppm'
            image.write_bytes(b'P6\n200 100\n255\n'+bytes((220,60,40))*200*100)
            plan=create_plan('아침 챙겨 먹기',24)
            for scene in plan['scenes']:scene['image_path']=str(image)
            plan['scenes'][0]['video_description']='새로운 컵이 아래에서 등장한다'
            plan['scenes'][1]['video_description']='다음 장면으로 화면이 전환된다'
            script=save_plan(plan,jobs/'script.json')
            prepared=prepare_narration(script,out/'narration')
            catalog=jobs/'catalog.json'
            # Use a short PCM fixture: no source speech reused.
            import wave
            sound=jobs/'MOCK_pop.wav'
            with wave.open(str(sound),'wb') as w:
                w.setparams((1,2,16000,0,'NONE','not compressed'));w.writeframes(b'\0\x10'*1600)
            catalog.write_text(json.dumps({'version':1,'sounds':{'pop':str(sound)}}))
            ffmpeg=Path(os.environ['SUNNY_TEST_FFMPEG'])
            ffprobe=ffmpeg.with_name('ffprobe.exe')
            bundle=save_recommendations(script,jobs/'review',sound_catalog=catalog,ffprobe=ffprobe)
            files=[p for p in (out/'narration').rglob('*') if p.is_file()]+[script,image,sound]
            before={str(p):(hashlib.sha256(p.read_bytes()).hexdigest(),p.stat().st_mtime_ns) for p in files}
            report=render_script(script,str(ffmpeg),job_dir=out/'video',layout=ReelLayout(),audio_config=Path(prepared['audio_config']),effects_config=Path(bundle['effects_config']))
            self.assertEqual(report['video_duration_seconds'],24)
            self.assertEqual(report['audio_duration_seconds'],24)
            self.assertTrue(report['full_decode_passed'])
            self.assertEqual([s['scene_id'] for s in report['sound_effects']],[1,5])
            self.assertEqual(validate_manifest(Path(prepared['manifest']))['voice']['duration_ms'],24000)
            self.assertEqual(before,{str(p):(hashlib.sha256(p.read_bytes()).hexdigest(),p.stat().st_mtime_ns) for p in files})
            review=json.loads(Path(bundle['review_json']).read_text(encoding='utf-8'))
            self.assertEqual(review['scenes'][0]['applied']['animation']['type'],'slide_up')
            self.assertEqual(review['scenes'][1]['applied']['animation']['type'],'fade_in')


if __name__=='__main__':unittest.main()
