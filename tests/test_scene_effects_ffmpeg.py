"""Native FFmpeg pixels/PCM and optional real Heami; generated fixtures only."""
import array
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
import wave

from app.editor.audio import AudioSettings,audio_arguments
from app.editor.layout import ReelLayout
from app.editor.local_reel import OUTPUT_ROOT
from app.editor.scene_effects import capture_effects
from app.editor.scene_media import render_media_segments
from app.editor.script_reel import render_script
from app.planner.reel_plan import JOBS_ROOT,create_plan,save_plan


def tone(path,frequency,duration,amplitude):
    pcm=array.array('h',(round(32767*amplitude*math.sin(2*math.pi*frequency*i/48000)) for i in range(round(duration*48000))))
    with wave.open(str(path),'wb') as w:
        w.setparams((1,2,48000,0,'NONE','not compressed'));w.writeframes(pcm.tobytes())


@unittest.skipUnless(os.environ.get('SUNNY_TEST_FFMPEG'),'Set SUNNY_TEST_FFMPEG for native effects tests')
class NativeEffectsTests(unittest.TestCase):
    def setUp(self):
        jobs=tempfile.TemporaryDirectory(dir=JOBS_ROOT);out=tempfile.TemporaryDirectory(dir=OUTPUT_ROOT)
        self.addCleanup(jobs.cleanup);self.addCleanup(out.cleanup)
        self.jobs,self.out=Path(jobs.name),Path(out.name)
        self.ffmpeg=Path(os.environ['SUNNY_TEST_FFMPEG']);self.ffprobe=self.ffmpeg.with_name('ffprobe.exe' if os.name=='nt' else 'ffprobe')
        self.layout=ReelLayout();self.plan=create_plan('아침 챙겨 먹기',24)
        self.image=self.jobs/'MOCK_rectangle.ppm';self.image.write_bytes(b'P6\n400 200\n255\n'+bytes((240,40,40))*400*200)

    def run_tool(self,args):
        return subprocess.run([str(self.ffmpeg),'-v','error','-nostdin',*args],capture_output=True,timeout=180,check=True)

    def bounds(self,video,time):
        raw=self.run_tool(['-ss',str(time),'-i',str(video),'-frames:v','1','-pix_fmt','rgb24','-f','rawvideo','pipe:1']).stdout
        self.assertEqual(len(raw),1080*1920*3)
        xs=[];ys=[]
        for p in range(0,len(raw),3):
            if raw[p]>170 and raw[p+1]<100 and raw[p+2]<100:
                pixel=p//3;xs.append(pixel%1080);ys.append(pixel//1080)
        if not xs:return None
        box=self.layout.image
        self.assertGreaterEqual(min(xs),box.x);self.assertLess(max(xs),box.right)
        self.assertGreaterEqual(min(ys),box.y);self.assertLess(max(ys),box.bottom)
        return {'width':max(xs)-min(xs)+1,'height':max(ys)-min(ys)+1,'y':(max(ys)+min(ys))/2}

    def animation(self,kind):
        config=self.jobs/'effects.json'
        config.write_text(json.dumps({'scenes':[{'scene_id':1,'animation':{'type':kind,'start_ms':0 if kind=='static' else 200,'duration_ms':0 if kind=='static' else 1000}}]}))
        binding=capture_effects(config,self.plan,self.ffprobe)
        scratch=self.jobs/'scratch';scratch.mkdir()
        render_media_segments([{'scene_id':1,'type':'image','path':str(self.image),'duration_seconds':2}],self.ffmpeg,scratch,layout=self.layout,effects=binding)
        video=scratch/'scene-1.mp4'
        self.run_tool(['-xerror','-i',str(video),'-map','0:v:0','-f','null','-'])
        return [self.bounds(video,t) for t in (0.1,0.7,1.4)]

    def test_zoom_in(self):
        a,b,c=self.animation('zoom_in')
        self.assertGreater(c['width'],a['width']+20)
        self.assertLessEqual(c['width'],404)
        self.assertAlmostEqual(c['width']/c['height'],2,delta=0.05)

    def test_zoom_out(self):
        a,b,c=self.animation('zoom_out');self.assertGreater(a['width'],c['width']+20)

    def test_fade_in(self):
        a,b,c=self.animation('fade_in');self.assertIsNone(a);self.assertIsNotNone(c)

    def test_fade_out(self):
        a,b,c=self.animation('fade_out');self.assertIsNotNone(a);self.assertIsNone(c)

    def test_slide_up(self):
        a,b,c=self.animation('slide_up');self.assertIsNone(a);self.assertGreater(b['y'],c['y']+100)

    def test_slide_down(self):
        a,b,c=self.animation('slide_down');self.assertIsNone(a);self.assertLess(b['y'],c['y']-100)

    def test_emphasis(self):
        a,b,c=self.animation('emphasis');self.assertGreater(b['width'],a['width']+20);self.assertAlmostEqual(a['width'],c['width'],delta=2)

    def test_static(self):
        a,b,c=self.animation('static');self.assertEqual(a,b);self.assertEqual(a,c);self.assertAlmostEqual(a['width'],400,delta=3)

    def sounds(self):
        sound=self.jobs/'MOCK_ding.wav';tone(sound,1800,0.1,0.8)
        config=self.jobs/'sounds.json'
        config.write_text(json.dumps({'scenes':[{'scene_id':1,'sound_effects':[{'type':'ding','file':sound.relative_to(JOBS_ROOT.parent).as_posix(),'at_ms':800,'volume':0.25}]}]}))
        return capture_effects(config,self.plan,self.ffprobe)

    def mix(self,voice=None,*,with_sfx=True):
        binding=self.sounds() if with_sfx else None; records=[]
        if voice is not None:records=[{'role':'voice','path':str(voice)}]
        inputs,options=audio_arguments(records,AudioSettings(),2,sound_effects=binding['inputs'] if binding else [])
        output=self.out/('mixed.m4a' if with_sfx else 'reference.m4a')
        self.run_tool(['-n','-f','lavfi','-i','anullsrc=r=48000:cl=stereo',*inputs,*options,'-t','2',str(output)])
        result=self.run_tool(['-xerror','-i',str(output),'-map','0:a:0','-ac','1','-ar','48000','-f','s16le','pipe:1'])
        values=array.array('h');values.frombytes(result.stdout)
        return [v/32768 for v in values]

    def test_sfx_placement_peak_limit_and_full_audio_decode(self):
        data=self.mix()
        def rms(start,end):
            segment=data[int(start*48000):int(end*48000)]
            return math.sqrt(sum(v*v for v in segment)/len(segment))
        self.assertLess(rms(0.1,0.7),0.0001)
        self.assertGreater(rms(0.82,0.88),0.004)
        self.assertLess(max(map(abs,data)),0.045)
        self.assertGreaterEqual(len(data),2*48000)

    def test_sfx_ducking_keeps_voice_level_and_source_bytes(self):
        voice=self.jobs/'MOCK_voice.wav';tone(voice,220,2,0.1)
        before=hashlib.sha256(voice.read_bytes()).hexdigest();reference=self.mix(voice,with_sfx=False);data=self.mix(voice)
        def projection(values,freq):
            start,end=int(0.82*48000),int(0.88*48000)
            return 2*abs(sum(values[i]*complex(math.cos(2*math.pi*freq*i/48000),math.sin(2*math.pi*freq*i/48000)) for i in range(start,end)))/(end-start)
        # Preserve the legacy mixer's actual mono->stereo behavior, not a
        # fabricated equality between source mono peak and encoded amplitude.
        self.assertAlmostEqual(projection(data,220),projection(reference,220),delta=0.002)
        self.assertLess(projection(data,1800),0.012)
        self.assertEqual(hashlib.sha256(voice.read_bytes()).hexdigest(),before)

    def test_corrupt_sfx_is_refused_by_real_probe(self):
        bad=self.jobs/'bad.wav';bad.write_bytes(b'not audio')
        config=self.jobs/'bad.json'
        config.write_text(json.dumps({'scenes':[{'scene_id':1,'sound_effects':[{'type':'pop','file':bad.relative_to(JOBS_ROOT.parent).as_posix(),'at_ms':0,'volume':0.1}]}]}))
        with self.assertRaisesRegex(ValueError,'SFX_AUDIO_INVALID'):capture_effects(config,self.plan,self.ffprobe)

    @unittest.skipUnless(os.name=='nt' and os.environ.get('SUNNY_TEST_HEAMI')=='1','Set SUNNY_TEST_HEAMI=1 on Windows')
    def test_real_heami_sfx_and_animation_keep_24_seconds(self):
        from app.editor.narration import prepare_narration,validate_manifest
        for scene in self.plan['scenes']:scene['image_path']=str(self.image)
        script=save_plan(self.plan,self.jobs/'script.json')
        prepared=prepare_narration(script,self.out/'narration')
        files=[p for p in (self.out/'narration').rglob('*') if p.is_file()]
        before={p:(p.read_bytes(),p.stat().st_mtime_ns) for p in files}
        effects=self.sounds()
        config=JOBS_ROOT.parent/effects['config_path']
        document=json.loads(config.read_text());document['scenes'][0]['animation']={'type':'zoom_in','start_ms':0,'duration_ms':1200}
        config.write_text(json.dumps(document))
        report=render_script(script,str(self.ffmpeg),job_dir=self.out/'video',layout=self.layout,
                             audio_config=Path(prepared['audio_config']),effects_config=config)
        self.assertEqual(report['audio_duration_seconds'],24)
        self.assertEqual(report['video_duration_seconds'],24)
        self.assertTrue(report['full_decode_passed']);self.assertEqual(len(report['sound_effects']),1)
        self.assertEqual(before,{p:(p.read_bytes(),p.stat().st_mtime_ns) for p in files})
        self.assertEqual(validate_manifest(Path(prepared['manifest']))['voice']['duration_ms'],24000)


if __name__=='__main__':unittest.main()
