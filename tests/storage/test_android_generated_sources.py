"""Generated roots keep explicit task/parent identities without weakening schema 1."""

import hashlib
import json
import unittest
from tests.storage import test_android_p1 as p1
from ioscoverage.storage.coverage_store import CoverageStoreError


class AndroidGeneratedSourceTests(unittest.TestCase):
    def fixture(self):
        fixture = p1.AndroidP1Tests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        return fixture

    def mutate(self,fixture,change=None):
        def mutation(apk,bundle):
            sources = json.loads(bundle['source-index.json'])
            sources['schema_version'] = 2
            sources['roots'][0]['gitlinks'] = {}
            sha = sources['files'][0]['sha256']
            sources['roots'].append(dict(source_root_id='generated',kind='generated',commit=fixture.sha,gitlink_path=None,
                parent_source_root_id='main',generation=dict(module_id=':app',tasks=[dict(task=':app:generateSource',inputs_sha256='b'*64,outputs={'A.java':sha})])))
            sources['files'][0]['source_root_id'] = 'generated'
            classes = json.loads(bundle['class-index.json'])
            classes['classes'][0]['source_root_id'] = 'generated'
            if change:
                change(sources)
            bundle['source-index.json'] = p1.encoded(sources)
            bundle['class-index.json'] = p1.encoded(classes)
            chain = json.loads(bundle['build-chain.json'])
            scope = json.loads(bundle['source-scope.json'])
            scope['compiler_inputs'][0]['source_root_id'] = 'generated'
            bundle['source-scope.json'] = p1.encoded(scope)
            chain.update(schema_version=3,source_scope_sha256=hashlib.sha256(bundle['source-scope.json']).hexdigest(),pipeline=dict(toolchain=fixture.manifest()['toolchain'],plugins=[dict(type='GeneratorFixture',filename=None,sha256=None)],artifacts=[],modules=[dict(module_id=':app',namespace=None,variant='main',source_root_id='main',commit=fixture.sha)]),
                         source_before_sha256=hashlib.sha256(p1.encoded(sources)).hexdigest(),source_after_sha256=hashlib.sha256(p1.encoded(sources)).hexdigest())
            bundle['build-chain.json'] = p1.encoded(chain)
        return mutation

    def test_executed_generator_snapshot_registration(self):
        fixture = self.fixture()
        manifest = fixture.manifest()
        artifacts = fixture.artifacts(manifest,self.mutate(fixture))
        result,_ = fixture.store.register_build(manifest,artifacts,1024*1024)
        self.assertEqual(result['artifact_state'],'ready')

    def test_missing_wrong_output_and_wrong_parent_rejected(self):
        changes = [lambda s:s['roots'][1]['generation'].update(tasks=[]),
                   lambda s:s['roots'][1]['generation']['tasks'][0]['outputs'].update({'A.java':'c'*64}),
                   lambda s:s['roots'][1].update(parent_source_root_id='missing'),
                   lambda s:s['roots'][1].update(commit='d'*40)]
        for change in changes:
            fixture = self.fixture()
            manifest = fixture.manifest()
            artifacts = fixture.artifacts(manifest,self.mutate(fixture,change))
            with self.assertRaises(CoverageStoreError):
                fixture.store.register_build(manifest,artifacts,1024*1024)


if __name__ == '__main__':
    unittest.main()
