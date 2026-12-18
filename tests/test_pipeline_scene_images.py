"""Existing Pipeline with optional local selection; no real renderer or network."""
import copy
import hashlib
import json
from pathlib import Path
import unittest
import test_reel_pipeline as existing
from app.pipeline.runner import resume
from app.pipeline.state_store import PipelineStore
from app.image_generator.base import ImageRequest
from app.image_generator.mock_provider import MockImageProvider


class PipelineSceneImagesTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import patch
        from app.pipeline import stages
        from app.editor.script_reel import load_script,build_ass
        from app.editor.layout import layout_manifest
        existing.PipelineTests.setUp(self)
        render=stages.render_script.side_effect
        def with_layout(script,*args,**kwargs):
            result=render(script,*args,**kwargs)
            plan,_=load_script(script);directory=kwargs['job_dir'];layout=kwargs['layout']
            (directory/'subtitles.ass').write_text(build_ass(plan,layout=layout),encoding='utf-8')
            (directory/'layout_manifest.json').write_text(json.dumps(layout_manifest(plan,layout)),encoding='utf-8')
            return result
        self.stack.enter_context(patch('app.pipeline.stages.render_script',side_effect=with_layout))
    tearDown=existing.PipelineTests.tearDown
    start=existing.PipelineTests.start

    def config(self):
        root=PipelineStore('config_location').root.parent
        source=root/'fixture.png';MockImageProvider().generate(ImageRequest(1,'',''),source)
        path=root/'images.json'
        path.write_text(json.dumps({'version':1,'asset_directory':str(root/'image_assets'),
            'scenes':[{'scene_id':i,'source':'fixture','file':str(source)} for i in range(1,6)]}),encoding='utf-8')
        return path,source

    def test_opt_in_images_complete_and_keep_original_pipeline_stages(self):
        path,source=self.config();result=self.start(image_config=path)
        self.assertEqual(result['status'],'completed')
        store=PipelineStore('sample');review=json.loads((store.root/'media/image-review.json').read_text(encoding='utf-8'))
        self.assertIn('layout',store.read()['config'])
        self.assertEqual([r['image_source'] for r in review['scenes']],['offline_fixture']*5)
        self.assertTrue(all(r['image_sha256']==hashlib.sha256(source.read_bytes()).hexdigest() for r in review['scenes']))
        final=json.loads((store.root/'result.json').read_text(encoding='utf-8'))
        self.assertEqual(final['media_source'],'local_scene_image_selection');self.assertFalse(final['external_api_used'])
        # A local path is not proof that its pixels are non-personal.
        local=json.loads(path.read_text(encoding='utf-8'));local['scenes'][0]['source']='local'
        local_path=path.with_name('local.json');local_path.write_text(json.dumps(local),encoding='utf-8')
        selected=self.start('explicit_local',image_config=local_path)
        self.assertIsNone(selected['personal_material_used'])
        local_result=json.loads((PipelineStore('explicit_local').root/'result.json').read_text(encoding='utf-8'))
        self.assertIsNone(local_result['personal_material_used'])

    def test_repeated_run_and_resume_do_not_mutate_receipts_or_images(self):
        path,_=self.config();self.start(image_config=path);store=PipelineStore('sample')
        before={p:(p.read_bytes(),p.stat().st_mtime_ns) for p in store.root.parent.rglob('*') if p.is_file()}
        self.assertEqual(self.start(image_config=path)['status'],'completed');self.assertEqual(resume('sample')['status'],'completed')
        self.assertEqual(before,{p:(p.read_bytes(),p.stat().st_mtime_ns) for p in before})

    def test_changed_source_blocks_resume_before_render(self):
        path,source=self.config();self.start(image_config=path);source.write_bytes(source.read_bytes()+b'tampered')
        report=resume('sample');self.assertEqual(report['status'],'blocked')
        self.assertEqual(report['error']['code'],'PIPELINE_IMAGES_INPUT_CHANGED');self.assertEqual(len(self.renders),1)

    def test_changing_selection_requires_new_run(self):
        path,_=self.config();self.start(image_config=path)
        document=json.loads(path.read_text());document['manual_overrides']=[{'scene_id':1,'source':'exclude'}];path.write_text(json.dumps(document))
        with self.assertRaises(ValueError):self.start(image_config=path)

    def test_fallback_missing_source_is_explicit_and_renderable(self):
        path,source=self.config();source.unlink()
        result=self.start(image_config=path);self.assertEqual(result['status'],'completed')
        review=json.loads((PipelineStore('sample').root/'media/image-review.json').read_text(encoding='utf-8'))
        self.assertTrue(all(r['fallback_used'] for r in review['scenes']))
        self.assertEqual({r['image_source'] for r in review['scenes']},{'mock_fallback'})

    def test_run_snapshot_mutation_blocks_completed_receipt_reuse(self):
        path,_=self.config();self.start(image_config=path)
        snapshot=next((PipelineStore('sample').root/'media/images').glob('*.png'));snapshot.write_bytes(b'changed')
        result=resume('sample');self.assertEqual(result['status'],'blocked')
        self.assertEqual(result['error']['code'],'PIPELINE_RECEIPT_CHANGED')

    def test_source_changed_during_render_preserves_output_but_refuses_recovery(self):
        from unittest.mock import patch
        from app.pipeline import stages
        path,source=self.config();raw=source.read_bytes();render=stages.render_script.side_effect
        def changed(*args,**kwargs):
            result=render(*args,**kwargs);source.write_bytes(raw+b'changed');return result
        with patch('app.pipeline.stages.render_script',side_effect=changed):result=self.start(image_config=path)
        self.assertEqual(result['status'],'blocked');self.assertEqual(result['error']['code'],'PIPELINE_IMAGES_INPUT_CHANGED')
        self.assertTrue(list(PipelineStore('sample').root.glob('images_rejected/*.json')))
        source.write_bytes(raw)
        result=resume('sample');self.assertEqual(result['status'],'blocked')
        self.assertEqual(result['error']['code'],'PIPELINE_IMAGES_RENDER_REQUIRES_NEW_RUN')


if __name__=='__main__':unittest.main()
