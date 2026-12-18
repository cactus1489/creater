"""Per-scene presentation keeps source pixels, narration and legacy layout intact."""
import copy
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from app.editor.layout import ReelLayout, build_layout_ass, layout_manifest, media_filter
from app.editor.scene_effects import animation_filter
from app.planner.reel_plan import create_plan
from app.planner.reel_plan import JOBS_ROOT


class PresentationTests(unittest.TestCase):
    def settings(self):
        return {**ReelLayout().to_dict(), 'scene_overrides':[
            {'scene_id':3,'image':{'x':240,'y':800,'width':466,'height':340},
             'support_text':'아침 메뉴는 전날 미리 정리'},
            {'scene_id':5,'support_text':'미리 준비해 둔 아침, 이렇게 완성!'}]}

    def test_roundtrip_preserves_legacy_default(self):
        self.assertNotIn('scene_overrides',ReelLayout().to_dict())
        layout=ReelLayout.from_dict(self.settings())
        self.assertEqual(layout.to_dict(),self.settings())
        self.assertEqual(ReelLayout.from_dict(layout.to_dict()),layout)

    def test_only_requested_scene_image_filter_changes(self):
        old=ReelLayout();new=ReelLayout.from_dict(self.settings())
        for scene in (1,2,4,5):
            self.assertEqual(media_filter(old,scene_id=scene),media_filter(new,scene_id=scene))
        filt=media_filter(new,scene_id=3)
        self.assertIn('min(iw,466)',filt);self.assertIn('min(ih,340)',filt)
        self.assertNotIn('crop',filt)
        self.assertIn('240+',filt);self.assertIn('800+',filt)

    def test_support_ass_separate_from_original_hook_and_captions(self):
        plan=create_plan('아침 챙겨 먹기',24);before=copy.deepcopy(plan)
        old=build_layout_ass(plan,ReelLayout());new=build_layout_ass(plan,ReelLayout.from_dict(self.settings()))
        for line in old.splitlines():
            if line.startswith('Dialogue:'):self.assertIn(line,new)
        supports=[line for line in new.splitlines() if ',Support,' in line]
        self.assertEqual(len(supports),2)
        self.assertIn('0:00:07.00,0:00:13.00',supports[0])
        self.assertIn('0:00:20.00,0:00:24.00',supports[1])
        self.assertIn(r'\clip(64,220,882,460)',supports[0])
        self.assertEqual(plan,before)

    def test_rejects_unknown_fields_duplicates_unsafe_rect_and_text(self):
        variants=[{'scene_id':3,'unknown':1},{'scene_id':True,'support_text':'x'},
                  {'scene_id':1,'support_text':'covers hook'},
                  {'scene_id':3,'image':{'x':0,'y':0,'width':100,'height':100}},
                  {'scene_id':3,'support_text':''},{'scene_id':3,'support_text':'x'*201}]
        for row in variants:
            with self.subTest(row=row),self.assertRaises(ValueError):
                ReelLayout.from_dict({'scene_overrides':[row]})
        with self.assertRaises(ValueError):
            ReelLayout.from_dict({'scene_overrides':[{'scene_id':3,'support_text':'x'}]*2})

    def test_animation_uses_scene_viewport_and_manifest_records_presentations(self):
        layout=ReelLayout.from_dict(self.settings());plan=create_plan('아침 챙겨 먹기',24)
        cue={'type':'zoom_in','start_ms':0,'duration_ms':1200}
        self.assertIn('s=466x340',animation_filter(layout,cue,scene_id=3))
        self.assertEqual(animation_filter(layout,cue,scene_id=5),animation_filter(ReelLayout(),cue))
        rows=layout_manifest(plan,layout)['scene_presentations']
        self.assertEqual([r['scene_id'] for r in rows],[3,5])
        self.assertEqual(rows[0]['support']['text'],'아침 메뉴는 전날 미리 정리')

    def test_support_text_cannot_inject_ass_or_control_characters(self):
        value={'scene_overrides':[{'scene_id':3,'support_text':r'{\pos(0,0)}Text'}]}
        ass=build_layout_ass(create_plan('아침 챙겨 먹기',24),ReelLayout.from_dict(value))
        self.assertNotIn(r'{\pos(0,0)}',ass)
        with self.assertRaises(ValueError):
            ReelLayout.from_dict({'scene_overrides':[{'scene_id':3,'support_text':'bad\x00text'}]})

    @unittest.skipUnless(os.environ.get('SUNNY_TEST_FFMPEG'),'Set SUNNY_TEST_FFMPEG for actual pixel test')
    def test_native_scene_image_is_smaller_repositioned_and_uncropped(self):
        from app.editor.scene_media import render_media_segments
        with tempfile.TemporaryDirectory(dir=JOBS_ROOT) as directory:
            folder=Path(directory);image=folder/'MOCK_green.ppm'
            image.write_bytes(b'P6\n600 400\n255\n'+bytes((20,230,20))*600*400)
            layout=ReelLayout.from_dict(self.settings());ffmpeg=Path(os.environ['SUNNY_TEST_FFMPEG'])
            render_media_segments([{'scene_id':3,'type':'image','path':str(image),'duration_seconds':1}],ffmpeg,folder,layout=layout)
            result=subprocess.run([str(ffmpeg),'-v','error','-i',str(folder/'scene-1.mp4'),'-frames:v','1',
                                   '-pix_fmt','rgb24','-f','rawvideo','pipe:1'],capture_output=True,check=True,timeout=60)
            self.assertEqual(len(result.stdout),1080*1920*3)
            pixels=[i//3 for i in range(0,len(result.stdout),3)
                    if result.stdout[i+1]>170 and result.stdout[i]<80 and result.stdout[i+2]<80]
            xs=[i%1080 for i in pixels];ys=[i//1080 for i in pixels]
            self.assertGreaterEqual(min(xs),240);self.assertLess(max(xs),706)
            self.assertGreaterEqual(min(ys),800);self.assertLess(max(ys),1140)
            self.assertAlmostEqual((max(xs)-min(xs)+1)/(max(ys)-min(ys)+1),1.5,delta=0.02)


if __name__=='__main__':unittest.main()
