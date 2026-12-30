"""Android HTTP receipt/auth/gzip contracts with real storage and scheduler state."""
import gzip
import hashlib
import http.client
import json
import logging
import threading
import time
import unittest
import uuid
from unittest.mock import patch

from tests.storage import test_android_p1 as fixtures

encoded = fixtures.encoded
from ioscoverage.server.http.server import ProbeHTTPServer
from ioscoverage.server.config import ProbeConfig
from ioscoverage.storage.analysis_state import AnalysisStateStore
from ioscoverage.analysis.scheduler import AnalysisScheduler
from ioscoverage.analysis.orchestrator import CycleAnalysisOrchestrator
from ioscoverage.analysis.single_build.analyzer import AnalysisConfiguration


def multipart(text, files):
    boundary = "android-p1-fixture"
    parts = []
    for name, value in text.items():
        parts.append(("--" + boundary + '\r\nContent-Disposition: form-data; name="' + name + '"\r\n\r\n').encode() + value + b"\r\n")
    for name, (filename, stream) in files.items():
        parts.append(("--" + boundary + '\r\nContent-Disposition: form-data; name="' + name + '"; filename="' + filename + '"\r\nContent-Type: application/octet-stream\r\n\r\n').encode() + stream.read() + b"\r\n")
    return b"".join(parts) + ("--" + boundary + "--\r\n").encode(), "multipart/form-data; boundary=" + boundary


class AndroidHTTPTests(unittest.TestCase):
    manifest = fixtures.AndroidP1Tests.manifest
    artifacts = fixtures.AndroidP1Tests.artifacts
    metadata = fixtures.AndroidP1Tests.metadata

    def setUp(self):
        fixtures.AndroidP1Tests.setUp(self)
        self.states = AnalysisStateStore(self.root / "db")
        config = AnalysisConfiguration(self.root / "db", self.root / "data", self.root / "analysis/single-build", project_registry=self.registry)
        self.scheduler = AnalysisScheduler(self.states, lambda: CycleAnalysisOrchestrator(config))
        probe = ProbeConfig(token="operator-fixture", packaging_token="packaging-fixture", run_upload_token="run-fixture", data_dir=self.root / "data", max_file_bytes=1000, max_run_bytes=1000, max_build_artifact_bytes=1000000, instance_id=str(uuid.uuid4()), logger=logging.getLogger("android-p1-null"), coverage_store=self.store, analysis_state_store=self.states, analysis_scheduler=self.scheduler)
        self.server = ProbeHTTPServer(("127.0.0.1", 0), probe)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close)

    def close(self):
        self.server.shutdown(); self.server.server_close(); self.thread.join(3)

    def request(self, method, path, body=b"", token="packaging-fixture", headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        connection.request(method, path, body, {"Authorization": "Bearer " + token, **(headers or {})})
        response = connection.getresponse(); value = json.loads(response.read()); status = response.status
        connection.close()
        return status, value

    def run_body(self, metadata):
        import io
        payload = bytes.fromhex("01c0c01007") + b"\x10\0\x07session" + b"\0" * 16
        body, content_type = multipart({"metadata": encoded(metadata), "sha256": hashlib.sha256(payload).hexdigest().encode()}, {"profile": (metadata["run_id"] + ".exec", io.BytesIO(payload))})
        return body, content_type, payload

    def test_permissions_capabilities_and_unchanged_health(self):
        status, value = self.request("GET", "/api/v1/capabilities")
        self.assertEqual(status, 200); self.assertFalse(value["platforms"]["android"]["analysis"])
        self.assertEqual(self.request("GET", "/api/v1/capabilities", token="run-fixture")[0], 403)
        self.assertEqual(self.request("GET", "/api/v1/capabilities", token="wrong")[0], 401)
        status, value = self.request("GET", "/health", token="wrong")
        self.assertEqual(status, 200); self.assertEqual(set(value), {"status", "server_version", "server_time", "instance_id"})

    def test_android_analysis_capability_requires_valid_installed_engine(self):
        with patch('ioscoverage.analysis.android.toolchain.load',return_value=(None,None,{})) as load:
            status,value = self.request('GET','/api/v1/capabilities')
            self.assertEqual(status,200)
            self.assertTrue(value['platforms']['android']['analysis'])
            load.assert_called_once_with(self.root)
        with patch('ioscoverage.analysis.android.toolchain.load',side_effect=ValueError('stale installation')):
            self.assertFalse(self.request('GET','/api/v1/capabilities')[1]['platforms']['android']['analysis'])

    def test_source_scope_permission_fixed_identity_and_no_input_side_effects(self):
        source=(self.repo/'A.java').read_bytes()
        model=dict(format='android-source-scope/1',schema_version=1,git_sha=self.sha,app_module=':app',
            variant='primaryDebug',application_id='com.example.app',toolchain=self.manifest()['toolchain'],
            exporter=dict(init_sha256='1'*64,normalizer_sha256='2'*64),app_inputs_complete=True,limitations=[],
            roots=[dict(source_root_id='main',kind='main',commit=self.sha)],compiler_inputs=[],
            components=[dict(module_id=':app',source_root_id='main',commit=self.sha,name='primaryDebug',variant='primaryDebug',
                role='app_source',source_sets=[dict(name='java',roots=['A.java'])],
                files=[dict(path='A.java',sha256=hashlib.sha256(source).hexdigest())])])
        path='/api/v1/cycles/'+self.cycle['id']+'/source-scope'
        before=self.states.get_state(self.cycle['id'])
        with self.store._database() as db: original=tuple(db.iterdump())
        headers={'Content-Type':'application/json'}
        self.assertEqual(self.request('POST',path,encoded(model),'run-fixture',headers)[0],403)
        status,first=self.request('POST',path,encoded(model),headers=headers)
        self.assertEqual(status,201,first)
        self.assertEqual(self.request('POST',path,encoded(model),headers=headers)[1],first)
        self.assertEqual(self.states.get_state(self.cycle['id']),before)
        with self.store._database() as db:self.assertEqual(tuple(db.iterdump()),original)
        model['repository_path']='/untrusted/repository'
        self.assertEqual(self.request('POST',path,encoded(model),headers=headers)[0],400)

    def test_source_scope_large_body_is_rejected_before_reading_or_publishing(self):
        from ioscoverage.storage.android_source_scope import MAX_BYTES
        path='/api/v1/cycles/'+self.cycle['id']+'/source-scope'
        status,value=self.request('POST',path,b'{}',headers={
            'Content-Type':'application/json','Content-Length':str(MAX_BYTES+1)})
        self.assertEqual((status,value['error']),(413,'request_too_large'))


    def test_pending_build_promotion_receipt_retry_and_failed_engine_dispatch(self):
        metadata = self.metadata(); body, content_type, payload = self.run_body(metadata)
        headers = {"Content-Type": content_type, "Content-Encoding": "gzip"}
        status, receipt = self.request("POST", "/api/v1/runs", gzip.compress(body), "run-fixture", headers)
        self.assertEqual(status, 202); self.assertEqual(receipt["profile_format"], "jacoco_exec")
        self.assertEqual(receipt["metadata_sha256"], hashlib.sha256(encoded(metadata)).hexdigest())
        self.assertEqual(receipt["sha256"], hashlib.sha256(payload).hexdigest())
        self.assertEqual(self.states.get_state(self.cycle["id"])["requested_generation"], 0)
        manifest = self.manifest(); artifacts = self.artifacts(manifest)
        build_body, build_type = multipart({"manifest": encoded(manifest)}, artifacts)
        status, registered = self.request("POST", "/api/v1/builds", build_body, headers={"Content-Type": build_type})
        self.assertEqual(status, 201, registered); self.assertEqual(registered["pending_runs_promoted"], 1)
        for _ in range(100):
            state = self.states.get_state(self.cycle["id"])
            if state["status"] == "failed":
                break
            time.sleep(.02)
        self.assertEqual(state["status"], "failed", state)
        self.assertEqual(state["error_code"], "android_analysis_not_available")
        status, replay = self.request("POST", "/api/v1/runs", body, "run-fixture", {"Content-Type": content_type})
        self.assertEqual(status, 200); self.assertTrue(replay["idempotent_replay"])
        status, build_replay = self.request("POST", "/api/v1/builds", build_body, headers={"Content-Type": build_type})
        self.assertEqual((status, build_replay["idempotent_replay"], build_replay["pending_runs_promoted"]),
                         (200, True, 1))
        self.assertEqual(self.states.get_state(self.cycle["id"])["requested_generation"], 1)
        ready_metadata = self.metadata()
        ready_body, ready_type, ready_payload = self.run_body(ready_metadata)
        status, accepted = self.request("POST", "/api/v1/runs", ready_body, "run-fixture", {"Content-Type": ready_type})
        self.assertEqual((status, accepted["run_state"], accepted["analyzable"]), (201, "uploaded", True))
        self.assertEqual(accepted["profile_format"], "jacoco_exec")
        self.assertEqual(accepted["metadata_sha256"], hashlib.sha256(encoded(ready_metadata)).hexdigest())
        self.assertEqual(accepted["sha256"], hashlib.sha256(ready_payload).hexdigest())
        self.assertEqual(self.states.get_state(self.cycle["id"])["requested_generation"], 2)
        self.assertTrue((self.store._run_directory(self.cycle["id"], metadata["run_id"]) / "payload.exec").is_file())

    def test_gzip_crc_members_and_over_limit_preserve_pending(self):
        metadata = self.metadata(); body, content_type, _ = self.run_body(metadata)
        compressed = gzip.compress(body)
        bad_crc = bytearray(compressed); bad_crc[-8] ^= 1
        for raw in (compressed + compressed, bytes(bad_crc), compressed[:-1], gzip.compress(b"x" * 1100000)):
            status, value = self.request("POST", "/api/v1/runs", raw, "run-fixture", {"Content-Type": content_type, "Content-Encoding": "gzip"})
            self.assertIn(status, (400, 413), value)
            self.assertIsNone(self.store._find_run(metadata["run_id"]))
