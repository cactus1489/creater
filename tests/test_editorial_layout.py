"""Opt-in A+B composition preserves legacy rendering and source text."""
import copy
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from app.editor.layout import ReelLayout,build_layout_ass,media_filter,layout_manifest
from app.planner.reel_plan import create_plan,JOBS_ROOT


def settings():
    return {'version':1,'title':{'rect':{'x':64,'y':200,'width':818,'height':132},'font_size':78,'min_font_size':78,'max_lines':1},
            'image':{'x':64,'y':440,'width':818,'height':800},
            'caption':{'rect':{'x':64,'y':1280,'width':818,'height':280},'font_size':60,'min_font_size':60,'max_lines':3},
            'editorial':{'version':1,'background':'F4F1EB','ink':'14252D','caption_background':'152831',
                         'upscale_images':True,'font_scale_percent':133,
                         'hook_lines':['아침, 또 거르셨나요?'],
                         'caption_lines':[['아침, 또 거르셨나요?'],['출근 준비하다 보면 밥','챙길 틈이 없죠.'],
                                          ['전날 메뉴를 정해 두면','아침 고민이 줄어요.'],
                                          ['오늘 저녁, 내일 먹을','간단한 한 끼를','준비해 봐요.'],
                                          ['내일 아침을 위해','저장해 두세요.']],
                         'support_area':{'x':64,'y':350,'width':818,'height':80},'support_font_size':36,
                         'supports':[{'scene_id':3,'text':'아침 메뉴는 전날 미리 정리'}, {'scene_id':5,'text':'미리 준비해 둔 아침, 이렇게 완성!'}],
                         'cover':{'scene_id':3,'source_width':506,'source_height':447,'center_x':170,'center_y':199,
                                  'width':168,'height':38,'rotation_degrees':20,'background':'EFE5E0',
                                  'ink':'36413E','font_size':26,'text':'오늘의 아침 메뉴'}}}


class EditorialTests(unittest.TestCase):
    def test_default_serialization_and_filter_stay_legacy(self):
        self.assertNotIn('editorial',ReelLayout().to_dict())
        self.assertIn('min(iw,818)',media_filter(ReelLayout()))

    def test_strict_roundtrip_and_upscale_is_explicit(self):
        value=settings();layout=ReelLayout.from_dict(value)
        self.assertEqual(layout.to_dict()['editorial'],value['editorial'])
        self.assertEqual(ReelLayout.from_dict(layout.to_dict()),layout)
        self.assertIn('scale=w=818:h=800',media_filter(layout))
        self.assertNotIn('crop',media_filter(layout))
        self.assertIn('F4F1EB',media_filter(layout))

    def test_hook_only_first_scene_and_caption_lines_preserved(self):
        plan=create_plan('아침 챙겨 먹기',24);before=copy.deepcopy(plan)
        ass=build_layout_ass(plan,ReelLayout.from_dict(settings()))
        hooks=[line for line in ass.splitlines() if line.startswith('Dialogue:') and ',Hook,' in line]
        self.assertEqual(len(hooks),1);self.assertIn('0:00:00.00,0:00:03.00',hooks[0])
        self.assertIn(r'간단한 한 끼를\N준비해 봐요.',ass)
        self.assertEqual(plan,before)

    def test_cover_only_scene_three_with_opaque_rotated_panel(self):
        ass=build_layout_ass(create_plan('아침 챙겨 먹기',24),ReelLayout.from_dict(settings()))
        cover=[line for line in ass.splitlines() if ',Cover' in line and line.startswith('Dialogue:')]
        self.assertEqual(len(cover),2)
        self.assertTrue(all('0:00:07.00,0:00:13.00' in line for line in cover))
        self.assertIn('오늘의 아침 메뉴',ass);self.assertIn(r'\frz20',ass)
        self.assertIn(r'\alpha&H00&',ass)

    def test_unknown_types_text_changes_and_unsafe_cover_rejected(self):
        for mutate in [lambda v:v['editorial'].update(unknown=True),
                       lambda v:v['editorial'].update(upscale_images=1),
                       lambda v:v['editorial']['cover'].update(center_x=-1),
                       lambda v:v['editorial']['cover'].update(text=r'{\pos(0,0)}'),
                       lambda v:v['editorial']['cover'].update(scene_id=4)]:
            value=settings();mutate(value)
            with self.subTest(value=value),self.assertRaises(ValueError):ReelLayout.from_dict(value)
        value=settings();value['editorial']['caption_lines'][2]=['다른 대사']
        with self.assertRaises(ValueError):build_layout_ass(create_plan('아침 챙겨 먹기',24),ReelLayout.from_dict(value))

    def test_manifest_has_cover_geometry_and_no_source_mutation_claim(self):
        result=layout_manifest(create_plan('아침 챙겨 먹기',24),ReelLayout.from_dict(settings()))
        self.assertIn('editorial',result)
        self.assertEqual(result['editorial']['cover']['scene_id'],3)

    def test_runtime_requires_correct_source_and_static_scene_without_writing_source(self):
        from app.editor.editorial_layout import validate_media
        from app.image_generator.base import ImageRequest
        from app.image_generator.mock_provider import MockImageProvider
        with tempfile.TemporaryDirectory(dir=JOBS_ROOT) as directory:
            image=Path(directory)/'MOCK_source.png'
            MockImageProvider().generate(ImageRequest(3,'','',506,447),image)
            before=(hashlib.sha256(image.read_bytes()).hexdigest(),image.stat().st_mtime_ns)
            layout=ReelLayout.from_dict(settings());media=[{'scene_id':3,'type':'image','path':str(image)}]
            validate_media(layout,media,None)
            self.assertEqual(before,(hashlib.sha256(image.read_bytes()).hexdigest(),image.stat().st_mtime_ns))
            bad=settings();bad['editorial']['cover']['source_width']=508
            with self.assertRaisesRegex(ValueError,'IMAGE_MISMATCH'):validate_media(ReelLayout.from_dict(bad),media,None)
            effects={'settings':{'scenes':[{'animation':{'type':'static'}}]*2+[{'animation':{'type':'zoom_in'}}]}}
            with self.assertRaisesRegex(ValueError,'STATIC_SCENE'):validate_media(layout,media,effects)

    @unittest.skipUnless(os.environ.get('SUNNY_TEST_FFMPEG'),'Set SUNNY_TEST_FFMPEG for real ASS opacity test')
    def test_native_cover_is_opaque_and_only_inside_scene_three_time(self):
        from app.editor.editorial_layout import cover_geometry
        layout=ReelLayout.from_dict(settings());geo=cover_geometry(layout)
        with tempfile.TemporaryDirectory(dir=JOBS_ROOT) as directory:
            folder=Path(directory);(folder/'check.ass').write_text(build_layout_ass(create_plan('아침 챙겨 먹기',24),layout),encoding='utf-8')
            def pixel(background,time):
                r=subprocess.run([os.environ['SUNNY_TEST_FFMPEG'],'-v','error','-nostdin','-f','lavfi',
                    '-i',f'color={background}:s=1080x1920:r=30:d=1','-vf',f'setpts=PTS+{time}/TB,ass=filename=check.ass',
                    '-frames:v','1','-pix_fmt','rgb24','-f','rawvideo','pipe:1'],cwd=folder,capture_output=True,check=True,timeout=60)
                self.assertEqual(len(r.stdout),1080*1920*3)
                x,y=round(geo['center_x']),round(geo['center_y']);offset=(y*1080+x)*3
                return r.stdout[offset:offset+3]
            self.assertEqual(pixel('red',10),pixel('blue',10))
            self.assertNotEqual(pixel('red',6),pixel('blue',6))


if __name__=='__main__':unittest.main()
