"""Artifact contracts; no browser, user data, or network."""

from dataclasses import replace
import hashlib
import json
import unittest

from app.flow.artifacts import Artifact, ArtifactError


def artifact(raw=b'{"not_media":true}\n', **changes):
    fields = dict(schema_version=1, artifact_id='fixture_001', asset_id='asset_001',
                  operation_key='operation_001', producer='fake_flow_adapter',
                  kind='fake_metadata', root_id='jobs', relative_path='downloads/a.fake_artifact.json',
                  sha256=hashlib.sha256(raw).hexdigest(), size_bytes=len(raw),
                  media_type='application/json', metadata={'not_media': True},
                  verification={'checks': ['sha256', 'size']})
    fields.update(changes)
    return Artifact(**fields)


class ArtifactTests(unittest.TestCase):
    def test_round_trip_and_optional_metadata(self):
        item = artifact()
        self.assertEqual(Artifact.from_json(item.to_json()), item)
        self.assertEqual(Artifact.from_dict(item.to_dict()), item)
        self.assertEqual(replace(item, metadata=None).metadata, {})

    def test_invalid_fields(self):
        for changes in ({'schema_version': 2}, {'schema_version': True}, {'artifact_id': ''},
                        {'asset_id': None}, {'size_bytes': True}, {'size_bytes': -1},
                        {'sha256': 'A' * 64}, {'kind': 'unknown'}, {'producer': 'bad\nvalue'},
                        {'verification': []}, {'metadata': {'x': float('nan')}},
                        {'metadata': {'x': object()}}):
            with self.subTest(changes=changes), self.assertRaises(ArtifactError):
                artifact(**changes)

    def test_kind_media_combinations(self):
        for kind, media in [('fake_metadata', 'image/png'), ('image', 'application/json'),
                            ('video', 'image/png'), ('synthetic_fixture', 'application/json')]:
            with self.subTest(kind=kind), self.assertRaises(ArtifactError):
                artifact(kind=kind, media_type=media)
        for kind, media in [('synthetic_fixture', 'image/png'), ('image', 'image/png'), ('video', 'video/mp4')]:
            self.assertEqual(artifact(kind=kind, media_type=media).kind, kind)
        self.assertNotEqual(artifact().kind, artifact(kind='synthetic_fixture', media_type='image/png').kind)

    def test_strict_deserialization(self):
        data = artifact().to_dict()
        for document in ({**data, 'unknown': 1}, {k: v for k, v in data.items() if k != 'sha256'}):
            with self.assertRaises(ArtifactError): Artifact.from_dict(document)
        for text in ('{}', '[]', '{', '{"schema_version":1,"schema_version":1}',
                     json.dumps(data).replace('true', 'NaN')):
            with self.assertRaises(ArtifactError): Artifact.from_json(text)

    def test_unsafe_paths(self):
        for path in ('../a', '/a', 'C:/a', 'a\\b', 'a//b', 'a/./b', 'a/../b',
                     'a:stream', 'a.', 'a ', 'CON', 'a/NUL.png', 'a/NUL .png', '.artifacts/x', 'a\x00b'):
            with self.subTest(path=path), self.assertRaises(ArtifactError): artifact(relative_path=path)

    def test_metadata_is_detached_and_deeply_immutable(self):
        metadata = {'nested': [{'value': 'synthetic'}]}
        item = artifact(metadata=metadata)
        metadata['nested'][0]['value'] = 'changed'
        self.assertEqual(item.to_dict()['metadata']['nested'][0]['value'], 'synthetic')
        with self.assertRaises(TypeError): item.metadata['nested'][0]['value'] = 'changed'
        exported = item.to_dict()
        exported['metadata']['nested'][0]['value'] = 'changed'
        self.assertEqual(item.to_dict()['metadata']['nested'][0]['value'], 'synthetic')

    def test_bounded_json_and_nested_duplicate_fields(self):
        with self.assertRaises(ArtifactError): artifact(metadata={'huge': 'x' * (1024 * 1024)})
        value = {}
        for _ in range(18): value = {'nested': value}
        with self.assertRaises(ArtifactError): artifact(metadata=value)
        with self.assertRaises(ArtifactError): Artifact.from_json(artifact().to_json().replace(
            '"not_media":true', '"not_media":true,"not_media":false'))

    def test_non_json_large_integer_is_rejected_consistently(self):
        with self.assertRaises(ArtifactError): artifact(metadata={'huge': 10**5000})
