"""V11/V12: Android schema-2 provenance, real immutable storage, promotion and crash recovery."""
import copy
import hashlib
import json
import uuid
import unittest
from unittest.mock import patch
from tests.storage import test_android_p1 as fixtures
from ioscoverage.storage.common import CoverageStoreError


def aggregation(metadata):
    sources = [dict(run_id=str(uuid.uuid4()), launch_id=str(uuid.uuid4()), process_id=1,
                    captured_at="2026-01-01T00:00:00Z", size=7, sha256="a" * 64, metadata_sha256="b" * 64)
               for _ in range(2)]
    return dict(metadata, trigger_reason="cross_launch_merge", app_state="unknown",
                aggregation=dict(schema_version=1, merger_version="jacoco-exec-0.8.16/1",
                                 sources=sorted(sources, key=lambda source: source["run_id"])))


class AndroidAggregationTests(unittest.TestCase):
    setUp = fixtures.AndroidP1Tests.setUp
    manifest = fixtures.AndroidP1Tests.manifest
    artifacts = fixtures.AndroidP1Tests.artifacts
    metadata = fixtures.AndroidP1Tests.metadata
    upload = fixtures.AndroidP1Tests.upload

    def test_pending_promotion_replay_and_no_virtual_sources(self):
        metadata = aggregation(self.metadata())
        run, duplicate = self.upload(metadata)
        self.assertFalse(duplicate)
        self.assertEqual(run["state"], "pending_build")
        self.assertEqual(self.store.analysis_state_store.get_state(self.cycle["id"])["requested_generation"], 0)
        for source in metadata["aggregation"]["sources"]:
            self.assertIsNone(self.store._find_run(source["run_id"]))
        manifest = self.manifest()
        self.store.register_build(manifest, self.artifacts(manifest), 1000000)
        self.assertTrue(self.store.get_run(metadata["run_id"])["analyzable"])
        self.assertEqual(self.store.analysis_state_store.get_state(self.cycle["id"])["requested_generation"], 1)
        self.assertTrue(self.upload(metadata)[1])
        self.assertEqual(self.store.analysis_state_store.get_state(self.cycle["id"])["requested_generation"], 1)
        changed = copy.deepcopy(metadata)
        changed["aggregation"]["sources"][0]["sha256"] = "c" * 64
        with self.assertRaises(CoverageStoreError): self.upload(changed)
        self.assertTrue((self.store._run_directory(self.cycle["id"], metadata["run_id"]) / "payload.exec").exists())

    def test_exact_post_rename_recovery_and_promotion_identity(self):
        metadata = aggregation(self.metadata(variant="alternateDebug"))
        with patch.object(self.store, "_insert_run", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt): self.upload(metadata)
        self.assertFalse(self.upload(metadata)[1])
        manifest = self.manifest()
        self.store.register_build(manifest, self.artifacts(manifest), 1000000)
        self.assertFalse(self.store.get_run(metadata["run_id"])["analyzable"])
        self.assertEqual(self.store.get_run(metadata["run_id"])["error_message"], "run_build_mismatch")

    def test_strict_provenance_negative_matrix(self):
        original = aggregation(self.metadata())
        mutations = [
            lambda m: m["aggregation"].update(extra=True),
            lambda m: m["aggregation"].update(schema_version=True),
            lambda m: m["aggregation"].update(merger_version=""),
            lambda m: m["aggregation"].update(merger_version="x" * 129),
            lambda m: m["aggregation"]["sources"].reverse(),
            lambda m: m["aggregation"]["sources"].append(m["aggregation"]["sources"][0]),
            lambda m: m["aggregation"]["sources"][0].update(run_id=m["run_id"]),
            lambda m: m["aggregation"]["sources"][0].update(size=True),
            lambda m: m["aggregation"]["sources"][0].update(size=0),
            lambda m: m["aggregation"]["sources"][0].update(size=2**63),
            lambda m: m["aggregation"]["sources"][0].update(sha256="X" * 64),
            lambda m: m["aggregation"]["sources"][0].update(captured_at="invalid"),
            lambda m: m["aggregation"]["sources"][0].update(capture_sequence=1),
            lambda m: m["aggregation"]["sources"][1].update(launch_id=m["aggregation"]["sources"][0]["launch_id"]),
            lambda m: m.update(app_state="foreground"),
            lambda m: m.update(trigger_reason="user_upload"),
            lambda m: m.update(application_id="x" * 65536),
        ]
        for index, mutate in enumerate(mutations):
            metadata = copy.deepcopy(original)
            mutate(metadata)
            with self.subTest(index=index), self.assertRaises(CoverageStoreError): self.upload(metadata)
            self.assertIsNone(self.store._find_run(metadata["run_id"]))

    def test_apk_frozen_contract_is_optional_and_strict(self):
        for value in ("android-run-aggregation/1", "unknown", True):
            manifest = self.manifest()
            def mutate(apk, bundle):
                metadata = json.loads(apk["assets/coverage/build.json"])
                metadata["run_aggregation_contract"] = value
                apk["assets/coverage/build.json"] = fixtures.encoded(metadata)
            artifacts = self.artifacts(manifest, mutate)
            if value == "android-run-aggregation/1":
                self.store.register_build(manifest, artifacts, 1000000)
            else:
                with self.assertRaises(CoverageStoreError): self.store.register_build(manifest, artifacts, 1000000)
