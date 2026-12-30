"""Receipt contract and concurrency tests using actual class, APK and exec bytes."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
import threading
import unittest
from unittest.mock import patch

from ioscoverage.storage import builds
from ioscoverage.storage.common import CoverageStoreError
from tests.storage import test_android_p1 as p1


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.f = p1.AndroidP1Tests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)

    def test_reject_downgrade_and_missing_installation(self):
        f = self.f
        for downgrade in ('class', 'source', 'both', 'plugin'):
            def change(apk, bundle):
                def put(name, doc):
                    bundle[name] = p1.encoded(doc)
                chain = json.loads(bundle['build-chain.json'])
                if downgrade in ('class','both'):
                    doc = json.loads(bundle['class-index.json'])
                    doc['schema_version'] = 1
                    for key in ('source_module_id', 'source_mappings', 'artifact_origins'):
                        doc['classes'][0].pop(key)
                    put('class-index.json',doc)
                if downgrade in ('source','both'):
                    doc = json.loads(bundle['source-index.json'])
                    doc['schema_version'] = 1
                    doc['roots'][0].pop('gitlinks')
                    put('source-index.json',doc)
                    chain['source_before_sha256'] = chain['source_after_sha256'] = p1.hashlib.sha256(bundle['source-index.json']).hexdigest()
                if downgrade == 'plugin':
                    chain['pipeline']['plugins'].pop()
                put('build-chain.json',chain)
            manifest = f.manifest()
            with self.subTest(downgrade=downgrade), self.assertRaises(CoverageStoreError) as error:
                f.store.register_build(manifest, f.artifacts(manifest, change), 1000000)
            self.assertEqual(error.exception.code, 'invalid_android_source_scope')
        self.assertIsNone(f.store._find_build(f.build_id))

    def test_run_during_validation_and_exact_concurrent_replay(self):
        f = self.f
        manifest = f.manifest()
        data = f.artifacts(manifest)
        second = {k:(name, io.BytesIO(raw.getvalue())) for k,(name,raw) in data.items()}
        entered, release = threading.Event(), threading.Event()
        validate = builds.validate_bundle
        def delayed(*args, **kwargs):
            entered.set()
            self.assertTrue(release.wait(10))
            return validate(*args, **kwargs)
        with patch.object(builds, 'validate_bundle', side_effect=delayed) as calls, ThreadPoolExecutor(3) as pool:
            initial = pool.submit(f.store.register_build, manifest, data, 1000000)
            try:
                self.assertTrue(entered.wait(5))
                again = pool.submit(f.store.register_build, manifest, second, 1000000)
                pending = pool.submit(f.upload, f.metadata()).result(timeout=5)
                self.assertFalse(pending[0]['analyzable'])
            finally:
                release.set()
            self.assertEqual(initial.result()[0]['pending_runs_promoted'], 1)
            self.assertTrue(again.result()[1])
            self.assertEqual(calls.call_count, 1)

    def test_round_closed_while_validation_runs(self):
        f = self.f
        manifest = f.manifest()
        original = builds.validate_bundle
        def close(*args, **kwargs):
            result = original(*args, **kwargs)
            with f.store._database() as db:
                db.execute("UPDATE cycle_rounds SET lifecycle='finalizing'")
            return result
        with patch.object(builds, 'validate_bundle', side_effect=close), self.assertRaises(CoverageStoreError):
            f.store.register_build(manifest, f.artifacts(manifest), 1000000)
        self.assertFalse((f.root/'analysis/android-measurability').exists())
