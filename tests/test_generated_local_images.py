"""AI-generated files remain local inputs, distinct from Mock and photographs."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

from app.image_generator import scene_images as si
from app.image_generator.base import ImageRequest
from app.image_generator.mock_provider import MockImageProvider
from app.planner.reel_plan import JOBS_ROOT,create_plan


class GeneratedLocalTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir=JOBS_ROOT);self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.plan=create_plan('아침 챙겨 먹기',24)
        self.image=self.root/'MOCK_test_input.png';MockImageProvider().generate(ImageRequest(1,'',''),self.image)
        self.path=self.root/'images.json'
        self.document={'version':1,'asset_directory':str(self.root/'content'),'scenes':[
            {'scene_id':1,'source':'generated_local','file':str(self.image),'review_status':'approved','matching_reason':'출근 가방 옆 식사 전 식탁을 표현하는 입력이라는 사용자 지정'}]}

    def capture(self,document=None):
        self.path.write_text(json.dumps(self.document if document is None else document),encoding='utf-8')
        return si.capture_images(self.path,self.plan,'unused','unused')

    def test_generated_source_is_distinct_and_does_not_generate(self):
        binding=self.capture();row=binding['inputs'][0]
        self.assertEqual(row['image_source'],'generated_local');self.assertFalse(row['fallback_used'])
        self.assertEqual(row['reason'],'GENERATED_LOCAL_FILE_VALIDATED')
        self.assertFalse(row['photorealism_verified'])

    def test_missing_file_or_matching_reason_rejected(self):
        for key in ('file','matching_reason'):
            document=copy.deepcopy(self.document);document['scenes'][0].pop(key)
            with self.subTest(key=key),self.assertRaises(ValueError):self.capture(document)

    def test_invalid_matching_reason_types_rejected(self):
        for reason in ('',True,12,{},'x'*2001):
            document=copy.deepcopy(self.document);document['scenes'][0]['matching_reason']=reason
            with self.subTest(reason=reason),self.assertRaises(ValueError):self.capture(document)

    def test_matching_reason_is_not_an_unknown_field_escape(self):
        document=copy.deepcopy(self.document);document['scenes'][0]['source']='local'
        with self.assertRaises(ValueError):self.capture(document)
        document=copy.deepcopy(self.document);document['scenes'][0]['unexpected']=True
        with self.assertRaises(ValueError):self.capture(document)

    def test_morning_generated_root_is_narrowly_allowed(self):
        with self.assertRaises(FileNotFoundError):si.LocalImageProvider().inspect('assets/generated/morning_reel/DOES_NOT_EXIST_TEST.png','unused','unused')
        for path in ('assets/generated/unapproved/none.png','assets/face/original/none.png','assets/voice/none.png'):
            with self.subTest(path=path),self.assertRaises(ValueError):si.LocalImageProvider().inspect(path,'unused','unused')

    def test_review_contains_provenance_and_no_human_visual_attestation(self):
        binding=self.capture();folder=self.root/'review'
        si.prepare_scene_images('generated_review',self.plan,folder,binding)
        review=json.loads((folder/'image-review.json').read_text(encoding='utf-8'));row=review['scenes'][0]
        self.assertEqual(row['image_source'],'generated_local')
        self.assertEqual(row['source_path'],binding['inputs'][0]['requested_path'])
        self.assertEqual(row['matching_reason'],self.document['scenes'][0]['matching_reason'])
        self.assertEqual(row['generation_origin'],'user_supplied_ai_generated')
        self.assertEqual(row['review_methods']['human_visual_review'],'not_attested_by_program')
        self.assertEqual(row['sha256'],row['image_sha256'])
        self.assertEqual((row['width'],row['height']),(540,960))
        self.assertFalse(review['submission_allowed'])

    def test_generated_missing_input_falls_back_explicitly(self):
        self.document['scenes'][0]['file']=str(self.root/'missing.png')
        row=self.capture()['inputs'][0]
        self.assertEqual(row['image_source'],'mock_fallback');self.assertTrue(row['fallback_used'])
        self.assertEqual(row['review_status'],'pending')

    def test_repeated_publish_preserves_generated_inputs_and_manifests(self):
        binding=self.capture();folder=self.root/'review';si.prepare_scene_images('generated_review',self.plan,folder,binding)
        before={p:(p.read_bytes(),p.stat().st_mtime_ns) for p in self.root.rglob('*') if p.is_file()}
        si.prepare_scene_images('generated_review',self.plan,folder,binding)
        self.assertEqual(before,{p:(p.read_bytes(),p.stat().st_mtime_ns) for p in before})


if __name__=='__main__':unittest.main()
