"""V11/V12/V17: real HTTP aggregation echoes, unchanged capabilities authorization."""
import gzip
import hashlib
from tests.server.test_android_p1 import AndroidHTTPTests as Base
from tests.storage.test_android_aggregation import aggregation


class AndroidAggregationHTTPTests(Base):
    def test_aggregate_pending_echo_and_replay(self):
        metadata=aggregation(self.metadata())
        body,content_type,_=self.run_body(metadata)
        headers={"Content-Type":content_type,"Content-Encoding":"gzip"}
        status,receipt=self.request("POST","/api/v1/runs",gzip.compress(body),"run-fixture",headers)
        self.assertEqual(status,202)
        self.assertEqual(receipt["metadata_sha256"],hashlib.sha256(self.store._canonical_json_bytes(metadata)).hexdigest())
        self.assertEqual(receipt["run_state"],"pending_build")
        self.assertFalse(receipt["analyzable"])
        self.assertEqual(self.request("POST","/api/v1/runs",gzip.compress(body),"run-fixture",headers)[0],200)
        for source in metadata["aggregation"]["sources"]:
            self.assertIsNone(self.store._find_run(source["run_id"]))
        status,capabilities=self.request("GET","/api/v1/capabilities")
        self.assertEqual(capabilities["platforms"]["android"]["run_aggregation_contract"],"android-run-aggregation/1")
