"""Local image provenance, shared visual direction and immutable selection."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.image_generator import scene_images as si
from app.image_generator.base import ImageRequest
from app.image_generator.mock_provider import MockImageProvider
from app.planner.reel_plan import JOBS_ROOT, create_plan


class SceneImagesTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(dir=JOBS_ROOT);self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.plan=create_plan('아침 챙겨 먹기',24)
        self.image=self.root/'MOCK.png';MockImageProvider().generate(ImageRequest(1,'',''),self.image)
        self.config={'version':1,'visual_style_id':'photorealistic_editorial','asset_directory':str(self.root/'assets'),'scenes':[]}
        self.path=self.root/'images.json'

    def capture(self,document=None):
        self.path.write_text(json.dumps(self.config if document is None else document,ensure_ascii=False),encoding='utf-8')
        return si.capture_images(self.path,self.plan,'unused','unused')

    def test_shared_style_in_every_prompt_and_no_invented_character(self):
        bible=si.build_visual_bible(self.plan,{})
        prompts=si.build_scene_prompts(self.plan,bible)
        self.assertEqual(bible['visual_style_id'],'photorealistic_editorial')
        self.assertEqual(bible['characters'],[])
        for row in prompts['scenes']:
            self.assertEqual(row['visual_style_id'],'photorealistic_editorial')
            self.assertIn(bible['common_style'],row['prompt'])
            self.assertIn('워터마크',row['negative_prompt'])
            self.assertIn('본문 이미지 영역',row['composition'])

    def test_explicit_character_space_and_object_constraints_reach_prompts(self):
        continuity={'characters':[{'id':'fictional_worker','description':'가상 성인, 짧은 검은 머리, 베이지 셔츠','scene_ids':[2,4]}],
                    'spaces':[{'id':'kitchen','description':'왼쪽 창문, 중앙 나무 식탁','scene_ids':[1,3,5]}],
                    'objects':[{'id':'cup','description':'흰색 무광 컵','scene_ids':[1,5]}]}
        bible=si.build_visual_bible(self.plan,continuity);rows=si.build_scene_prompts(self.plan,bible)['scenes']
        self.assertIn('베이지 셔츠',rows[1]['prompt']);self.assertNotIn('베이지 셔츠',rows[0]['prompt'])
        self.assertIn('중앙 나무 식탁',rows[0]['prompt']);self.assertIn('흰색 무광 컵',rows[4]['prompt'])

    def test_style_overrides_unknown_fields_and_duplicate_scenes_rejected(self):
        cases=[{**self.config,'visual_style_id':'cartoon'},{**self.config,'unknown':True},
               {**self.config,'scenes':[{'scene_id':1,'source':'fixture','visual_style_id':'cartoon'}]},
               {**self.config,'scenes':[{'scene_id':1,'source':'fixture'}]*2}]
        for value in cases:
            with self.subTest(value=value),self.assertRaises(ValueError):self.capture(value)

    def test_bad_continuity_reference_rejected(self):
        for rows in ([{'id':'x','description':'coat','scene_ids':[6]}],[{'id':'x','description':'coat','scene_ids':[1,1]}]):
            with self.assertRaises(ValueError):si.build_visual_bible(self.plan,{'characters':rows})

    def test_local_file_hash_resolution_and_aspect_evidence(self):
        result=si.LocalImageProvider().inspect(self.image,'unused','unused')
        self.assertEqual(result['sha256'],hashlib.sha256(self.image.read_bytes()).hexdigest())
        self.assertEqual((result['width'],result['height']),(540,960))
        self.assertEqual(result['aspect_ratio'],'9:16')

    def test_unsupported_extension_and_corrupt_png_rejected(self):
        for name,raw in [('file.gif',b'GIF89a'),('bad.png',b'not png')]:
            path=self.root/name;path.write_bytes(raw)
            with self.assertRaises(ValueError):si.LocalImageProvider().inspect(path,'unused','unused')

    def test_crc_corruption_is_not_accepted(self):
        raw=bytearray(self.image.read_bytes());raw[-5]^=1
        bad=self.root/'crc.png';bad.write_bytes(raw)
        with self.assertRaises(ValueError):si.LocalImageProvider().inspect(bad,'unused','unused')

    def test_resolution_and_extreme_aspect_rejected(self):
        for width,height in ((32,64),(128,2048)):
            path=self.root/f'{width}.png';MockImageProvider().generate(ImageRequest(1,'','',width,height),path)
            with self.assertRaises(ValueError):si.LocalImageProvider().inspect(path,'unused','unused')

    def test_private_remote_escape_and_missing_paths(self):
        for path in ('https://invalid.invalid/a.png','../a.png','assets/voice/private.png','jobs/browser_profiles/a.png'):
            with self.subTest(path=path),self.assertRaises(ValueError):si.LocalImageProvider().inspect(path,'unused','unused')
        with self.assertRaises(FileNotFoundError):si.LocalImageProvider().inspect(self.root/'missing.png','unused','unused')

    def test_missing_and_invalid_images_record_fallback(self):
        self.config['scenes']=[{'scene_id':1,'source':'local','file':str(self.root/'missing.png')}]
        row=self.capture()['inputs'][0]
        self.assertEqual(row['image_source'],'mock_fallback');self.assertTrue(row['fallback_used'])
        self.assertEqual(row['reason'],'IMAGE_FILE_MISSING')

    def test_invalid_approved_source_does_not_approve_fallback(self):
        self.config['scenes']=[{'scene_id':1,'source':'local','file':str(self.root/'missing.png'),'review_status':'approved'}]
        self.assertEqual(self.capture()['inputs'][0]['review_status'],'pending')

    def test_hardlinked_source_is_rejected(self):
        import os
        os.link(self.image,self.root/'linked.png')
        with self.assertRaises(ValueError):si.LocalImageProvider().inspect(self.image,'unused','unused')

    def test_fixture_and_local_source_labels_are_distinct(self):
        self.config['scenes']=[{'scene_id':1,'source':'local','file':str(self.image)},
                               {'scene_id':2,'source':'fixture','file':str(self.image)},{'scene_id':3,'source':'fixture'}]
        rows=self.capture()['inputs']
        self.assertEqual([r['image_source'] for r in rows[:3]],['local_image','offline_fixture','offline_fixture'])
        self.assertTrue(all(r['photorealism_verified'] is False for r in rows))

    def test_manual_override_and_exclusion_win(self):
        self.config['scenes']=[{'scene_id':1,'source':'local','file':str(self.image)}]
        self.config['manual_overrides']=[{'scene_id':1,'source':'exclude'}]
        row=self.capture()['inputs'][0]
        self.assertTrue(row['manual_override']);self.assertEqual(row['reason'],'MANUALLY_EXCLUDED')
        self.assertEqual(row['image_source'],'mock_fallback')

    def test_expected_binding_blocks_modified_source(self):
        self.config['scenes']=[{'scene_id':1,'source':'local','file':str(self.image)}]
        binding=self.capture();raw=self.image.read_bytes();self.image.write_bytes(raw+b'changed')
        with self.assertRaises(ValueError):si.capture_images(self.path,self.plan,'unused','unused',expected=binding)

    def test_publish_reuses_files_without_mutation(self):
        binding=self.capture();folder=self.root/'media'
        si.prepare_scene_images('run_one',self.plan,folder,binding)
        files=[p for p in self.root.rglob('*') if p.is_file()]
        before={p:(p.read_bytes(),p.stat().st_mtime_ns) for p in files}
        si.prepare_scene_images('run_one',self.plan,folder,binding)
        self.assertEqual(before,{p:(p.read_bytes(),p.stat().st_mtime_ns) for p in files})
        review=json.loads((folder/'image-review.json').read_text(encoding='utf-8'))
        self.assertEqual(review['run_id'],'run_one');self.assertEqual(len(review['scenes']),5)
        self.assertTrue(review['submission_allowed'] is False)

    def test_only_replaced_scene_gets_new_content_artifact(self):
        self.config['scenes']=[{'scene_id':i,'source':'fixture','file':str(self.image)} for i in range(1,6)]
        first=self.capture();si.prepare_scene_images('run_a',self.plan,self.root/'a',first)
        before=json.loads((self.root/'a/image-review.json').read_text(encoding='utf-8'))['scenes']
        replacement=self.root/'replacement.png';MockImageProvider().generate(ImageRequest(2,'',''),replacement)
        self.config['manual_overrides']=[{'scene_id':3,'source':'fixture','file':str(replacement)}]
        second=self.capture();si.prepare_scene_images('run_b',self.plan,self.root/'b',second)
        after=json.loads((self.root/'b/image-review.json').read_text(encoding='utf-8'))['scenes']
        for i in (0,1,3,4):
            self.assertEqual(before[i]['image_path'],after[i]['image_path']);self.assertEqual(before[i]['image_sha256'],after[i]['image_sha256'])
        self.assertNotEqual(before[2]['image_sha256'],after[2]['image_sha256'])
        self.assertEqual(len(list((self.root/'assets').glob('*.png'))),2)

    def test_tampered_content_artifact_is_never_overwritten(self):
        binding=self.capture();si.prepare_scene_images('run',self.plan,self.root/'media',binding)
        path=next((self.root/'assets').glob('*.png'));path.write_bytes(b'changed')
        with self.assertRaises(ValueError):si.prepare_scene_images('run',self.plan,self.root/'media',binding)
        self.assertEqual(path.read_bytes(),b'changed')

    def test_no_network_or_external_provider_called(self):
        with patch('socket.socket',side_effect=AssertionError('NO_NETWORK')),patch('app.image_generator.pipeline.select_provider',side_effect=AssertionError('NO_EXTERNAL_PROVIDER')):
            binding=self.capture();si.prepare_scene_images('run',self.plan,self.root/'media',binding)

    def test_prepare_cli_publishes_review_without_renderer(self):
        import io
        from contextlib import redirect_stdout
        from app.planner.reel_plan import save_plan
        script=save_plan(self.plan,self.root/'script.json');self.capture()
        stream=io.StringIO()
        with redirect_stdout(stream),patch('app.pipeline.runner.run',side_effect=AssertionError('NO_RENDER')):
            self.assertEqual(si.main(['--script',str(script),'--image-config',str(self.path),'--output-dir',str(self.root/'review'),'--run-id','review_only']),0)
        result=json.loads(stream.getvalue());self.assertFalse(result['render_executed'])
        self.assertTrue(Path(result['review_manifest']).is_file())


if __name__=='__main__':unittest.main()
