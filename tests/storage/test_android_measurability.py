"""Current scope persistence preserves immutable inputs and rejects damaged dependencies."""

import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
import uuid

from ioscoverage.analysis.android.measurability import create
from ioscoverage.storage.android_measurability import (
    bind_build, build_context, head_context, head_reference,
    load_context, publish_context, publish_head,
)
from ioscoverage.storage.common import CoverageStoreError
from tests.storage import test_android_p1 as p1


class AndroidContextStorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.cycle, self.build = str(uuid.uuid4()), str(uuid.uuid4())
        self.document = create(project='fixture', git_sha='a'*40, variant='debug', manifest_sha256='b'*64)

    def test_completion_reentry_binding_and_frozen_originals(self):
        reference = publish_context(self.root, self.cycle, self.document)
        before = {p:p.read_bytes() for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(publish_context(self.root,self.cycle,self.document), reference)
        bind_build(self.root,self.cycle,self.build,(),reference)
        document, actual = build_context(self.root,self.cycle,self.build,(),project='fixture',
            git_sha='a'*40,variant='debug',manifest_sha256='b'*64)
        self.assertEqual((document,actual),(self.document,reference))
        for path, raw in before.items(): self.assertEqual(path.read_bytes(), raw)
        publish_head(self.root,self.cycle,self.document,reference)
        discovered = head_reference(self.root,self.cycle,project='fixture',git_sha='a'*40,variant='debug')
        self.assertEqual(discovered,reference)
        self.assertIsNone(head_reference(self.root,self.cycle,project='fixture',git_sha='c'*40,variant='debug'))
        self.assertEqual(head_context(self.root,self.cycle,reference,project='fixture',git_sha='a'*40),self.document)

    def test_missing_tampered_or_wrong_identity_never_becomes_empty_scope(self):
        reference = publish_context(self.root,self.cycle,self.document)
        for field, value in (('git_sha','c'*40),('variant','release'),('manifest_sha256','c'*64)):
            kwargs=dict(project='fixture',git_sha='a'*40,variant='debug',manifest_sha256='b'*64)
            kwargs[field]=value
            with self.subTest(field=field),self.assertRaises(ValueError):
                load_context(self.root,self.cycle,reference,**kwargs)
        path=self.root/'android-measurability'/self.cycle/reference['context_sha256']/'measurability.json'
        path.write_bytes(path.read_bytes()+b'changed')
        with self.assertRaises(Exception):
            load_context(self.root,self.cycle,reference,project='fixture',git_sha='a'*40,variant='debug',manifest_sha256='b'*64)


class AndroidModelIntakeTests(unittest.TestCase):
    def setUp(self):
        self.fixture=p1.AndroidP1Tests();self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        f=self.fixture
        source=(f.repo/'A.java').read_bytes()
        self.model=dict(format='android-source-scope/1',schema_version=1,git_sha=f.sha,
            app_module=':app',variant='primaryDebug',application_id='com.example.app',toolchain=f.manifest()['toolchain'],
            exporter=dict(init_sha256='1'*64,normalizer_sha256='2'*64),app_inputs_complete=True,limitations=[],
            roots=[dict(source_root_id='main',kind='main',commit=f.sha)],components=[dict(
                module_id=':app',source_root_id='main',commit=f.sha,name='primaryDebug',variant='primaryDebug',
                role='app_source',source_sets=[dict(name='main',roots=['A.java'])],
                files=[dict(path='A.java',sha256=hashlib.sha256(source).hexdigest())])],compiler_inputs=[])

    def test_import_has_no_cycle_build_run_or_generation_side_effect(self):
        f=self.fixture
        with f.store._database() as db: before=tuple(db.iterdump())
        reference=f.store.register_source_scope(f.cycle['id'],self.model)
        with f.store._database() as db: self.assertEqual(tuple(db.iterdump()),before)
        self.assertEqual(f.store.register_source_scope(f.cycle['id'],self.model),reference)
        self.assertEqual(head_reference(f.root/'analysis',f.cycle['id'],project='android',git_sha=f.sha,
            variant='primaryDebug'),reference)

    def test_model_only_rejects_compilation_claim_wrong_source_and_symlink(self):
        f=self.fixture
        invalid=[]
        wrong=copy.deepcopy(self.model);wrong['compiler_inputs']=[{}];invalid.append(wrong)
        wrong=copy.deepcopy(self.model);wrong['components'][0]['files'][0]['sha256']='c'*64;invalid.append(wrong)
        wrong=copy.deepcopy(self.model);wrong['git_sha']='d'*40;invalid.append(wrong)
        for model in invalid:
            with self.assertRaises(CoverageStoreError): f.store.register_source_scope(f.cycle['id'],model)

    def test_new_build_requires_upgrade_without_changing_exact_legacy_bytes(self):
        f=self.fixture;manifest=f.manifest()
        artifacts=f.artifacts(manifest,legacy=True)
        with self.assertRaises(CoverageStoreError) as error:
            f.store.register_build(manifest,artifacts,1024*1024)
        self.assertEqual(error.exception.code,'android_source_scope_required')
