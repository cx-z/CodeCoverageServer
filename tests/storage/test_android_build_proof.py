"""A material producer cannot select its own transform or dependency identities."""

import unittest

from ioscoverage.analysis.android.publication import identity
from ioscoverage.storage.android_build_proof import CORE, PROFILE, validate_producer


class BuildProofTests(unittest.TestCase):
    def setUp(self):
        self.plugins = [
            dict(type='coverage-engine-profile:'+PROFILE, filename='org.jacoco.core-0.8.16-asm-bounds-v1.jar',sha256=CORE),
            dict(type='coverage-engine-installation:'+PROFILE,filename='engine.json',sha256='1'*64),
        ]
        self.chain = dict(schema_version=3, pipeline=dict(plugins=self.plugins,artifacts=[],
            modules=[dict(module_id=m,source_root_id='main') for m in (':app', ':lib')]),transforms={
            'a/Foo':[dict(transform='public-scoped-classes:'+identity(self.plugins),before='a'*64,after='b'*64)]})
        self.item = dict(name='a/Foo',module_id=':app',compiler_sha256='a'*64,sha256='b'*64,source_module_id=':app',source_status='bound',
                         source_root_id='main',source_path='Foo.java',artifact_origins=[],source_mappings={})
        self.files = dict(schema_version=2,roots=[dict(source_root_id='main')], files=[dict(module_id=':app',source_root_id='main',path='Foo.java',archive_path='snapshot')])

    def check(self, source=b'package a; class Foo {}'):
        validate_producer(self.chain,dict(classes=[self.item],schema_version=2),self.files,lambda _:source)

    def test_profile_transform_and_lexical_package(self):
        self.check()
        with self.assertRaises(ValueError):
            self.check(b'package decoy; class Foo {}')
        self.chain['transforms']['a/Foo'][0]['transform']='other'
        with self.assertRaises(ValueError):
            self.check()
        self.plugins[0]['sha256']='0'*64
        self.chain['transforms']['a/Foo'][0]['transform']='public-scoped-classes:'+identity(self.plugins)
        with self.assertRaises(ValueError):
            self.check()

    def test_precompiled_component(self):
        self.item.update(module_id='external:one',source_status='external/no_source',artifact_origins=['two'])
        with self.assertRaises(ValueError):
            self.check()
        self.item['artifact_origins']=['one']
        self.check()

    def test_same_package_owner_requires_direct_alias(self):
        self.item['module_id'] = ':lib'
        with self.assertRaises(ValueError):
            self.check()
        mapping = dict(class_name='a/Foo', source_root_id='main', source_path='Foo.java', source_module_id=':app')
        self.item['source_mappings']['1'] = mapping
        with self.assertRaises(ValueError):
            self.check()
        mapping['class_name'] = 'a/Owner'
        owner = dict(self.item, name='a/Owner', module_id=':app', compiler_sha256='b'*64, source_mappings={})
        validate_producer(self.chain,dict(classes=[self.item, owner], schema_version=2),
                          self.files, lambda _: b'package a; class Owner {}')

    def test_intermediate_plugin_and_continuity(self):
        self.plugins.append(dict(type='HostPlugin', filename='host.jar', sha256='e'*64))
        steps = self.chain['transforms']['a/Foo']
        steps[0].update(before='c'*64, transform='public-scoped-classes:'+identity(self.plugins))
        steps.insert(0,dict(transform='HostPlugin',before='a'*64,after='c'*64))
        self.check()
        for key, wrong in [('transform','unknown'),('after','d'*64)]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                old = steps[0][key]
                steps[0][key] = wrong
                self.check()
            steps[0][key] = old
