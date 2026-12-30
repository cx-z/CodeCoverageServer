"""Mixed-platform persistence and registration contracts using isolated inputs."""
import copy
import hashlib
import io
import json
import sqlite3
import struct
import zlib
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

from tests.helpers import success_document

from ioscoverage.projects import ProjectRegistry, ProjectRegistryError
from ioscoverage.storage.coverage_store import CoverageStore, CoverageStoreError
from ioscoverage.storage.schema_v5 import migrate_v5
from ioscoverage.storage.android_class import jacoco_class_id
from ioscoverage.storage.analysis_state import AnalysisStateStore


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def zipped(values):
    stream = io.BytesIO()
    with ZipFile(stream, "w") as archive:
        for name, raw in values.items():
            archive.writestr(ZipInfo(name), raw)
    return stream.getvalue()


def binary_manifest():
    """Builds a small binary XML fixture with literal package/version attributes."""
    strings = ["manifest", "package", "versionName", "versionCode", "com.example.app", "1.0", "http://schemas.android.com/apk/res/android"]
    values = [bytes([len(v), len(v)]) + v.encode() + b"\0" for v in strings]
    offsets = []; cursor = 0
    for value in values:
        offsets.append(cursor); cursor += len(value)
    pool_size = 28 + len(strings) * 4 + cursor
    pool = struct.pack("<HHIIIIII", 1, 28, pool_size, len(strings), 0, 256, 28 + len(strings) * 4, 0) + struct.pack("<" + "I" * len(strings), *offsets) + b"".join(values)
    attrs = b"".join(struct.pack("<IIIHBBI", 0xffffffff if name == 1 else 6, name, 0xffffffff, 8, 0, kind, value) for name,kind,value in ((1,3,4), (2,3,5), (3,16,1)))
    node = struct.pack("<HHIII", 0x102, 16, 36 + len(attrs), 1, 0xffffffff) + struct.pack("<IIHHHHHH", 0xffffffff, 0, 20, 20, 3, 0, 0, 0) + attrs
    return struct.pack("<HHI", 3, 8, 8 + len(pool) + len(node)) + pool + node


def dex_fixture(class_id, probes=2):
    """Models D8's actual constant/register/call binding for focused parser tests."""
    values = ["LA;", "$jacocoInit", "Lorg/jacoco/agent/rt/internal_0d33b58/Offline;", "getProbes", "[Z", "J", "Ljava/lang/String;", "I", "A"]
    strings = [v.encode() for v in values]
    so = 112; to = so + len(strings) * 4; po = to + 6 * 4
    mo = po + 24; co = mo + 16; data_start = co + 32
    data = b""; offsets = []
    for value in strings:
        offsets.append(data_start + len(data)); data += bytes([len(value)]) + value + b"\0"
    params = data_start + len(data)
    data += struct.pack("<IHHH",3,3,4,5)
    class_data_offset = data_start + len(data)
    code_offset = (class_data_offset + 16 + 3) & ~3
    def uleb(value):
        result = b""
        while value >= 128:
            result += bytes([(value & 127) | 128]); value >>= 7
        return result + bytes([value])
    data += bytes([0,0,1,0,0,9]) + uleb(code_offset)
    raw = bytearray(code_offset + 16)
    raw[:8] = b"dex\n035\0"
    code = b"\x18\x02" + struct.pack("<Q", class_id) + struct.pack("<HH",0x001a,8) + struct.pack("<HH",0x0113,probes) + bytes.fromhex("7140010032100c001100")
    raw.extend(code)
    for offset,value in ((32,len(raw)), (36,112), (40,0x12345678), (56,len(strings)), (60,so), (64,6), (68,to), (72,2), (76,po), (88,2), (92,mo), (96,1), (100,co)):
        struct.pack_into("<I",raw,offset,value)
    for i,value in enumerate(offsets):struct.pack_into("<I",raw,so+i*4,value)
    for i,value in enumerate((0,2,4,5,6,7)):struct.pack_into("<I",raw,to+i*4,value)
    struct.pack_into("<III",raw,po,0,2,0)
    struct.pack_into("<III",raw,po+12,0,2,params)
    struct.pack_into("<HHI",raw,mo,0,0,1)
    struct.pack_into("<HHI",raw,mo+8,1,1,3)
    struct.pack_into("<I",raw,co+24,class_data_offset)
    raw[data_start:data_start+len(data)] = data
    struct.pack_into("<HHHHII",raw,code_offset,4,0,4,0,0,len(code)//2)
    raw[12:32] = hashlib.sha1(raw[32:]).digest()
    struct.pack_into("<I",raw,8,zlib.adler32(raw[12:]) & 0xffffffff)
    return bytes(raw)


class AndroidP1Tests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.repo = self.root / "repo"
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        (self.repo / "A.java").write_text("class A { static int a() { return 1; } }\n")
        subprocess.run(["git", "-C", str(self.repo), "add", "A.java"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "fixture"], check=True)
        self.sha = subprocess.check_output(["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True).strip()
        self.registry_doc = {"schema_version": 2, "projects": [dict(project="android", display_name="Android", repository_path=str(self.repo), gitlab=dict(host="git.example.test", project_path="mobile/android"), platform="android", coverage_engine="jacoco", allowed_application_ids=["com.example.app"])]}
        self.registry = ProjectRegistry.from_document(self.registry_doc)
        self.store = CoverageStore(self.root / "db", self.root / "data", self.registry, object())
        self.cycle = self.store.create_cycle(dict(schema_version=1, project="android", target_branch="main", base_sha=self.sha, head_sha=self.sha))
        self.build_id = str(uuid.uuid4())

    def manifest(self):
        return dict(schema_version=2, platform="android", coverage_engine="jacoco", build_id=self.build_id, cycle_id=self.cycle["id"], git_sha=self.sha, target_sha_at_build=self.sha, merge_base_sha=self.sha, application_id="com.example.app", variant="primaryDebug", version_name="1.0", version_code=1, jacoco_version="0.8.16", process_scope="main", scope_policy="all-packaged-v1", toolchain=dict(agp="8.10.1", gradle="8.13", kotlin="1.8.10", jdk="21"), artifacts={})

    def artifacts(self, manifest, mutate=None, *, legacy=False):
        source = (self.repo / "A.java").read_bytes()
        sources = dict(schema_version=1, roots=[dict(source_root_id="main", kind="main", commit=self.sha, gitlink_path=None)], files=[dict(source_root_id="main", path="A.java", archive_path="sources/A.java", sha256=hashlib.sha256(source).hexdigest(), module_id=":app")])
        # A genuine compiler output; no mocked class validator on the success path.
        subprocess.run(["/Applications/Android Studio.app/Contents/jbr/Contents/Home/bin/javac", "-g", str(self.repo / "A.java")], check=True, capture_output=True)
        raw_class = (self.repo / "A.class").read_bytes()
        sha = hashlib.sha256(raw_class).hexdigest()
        classes = dict(schema_version=1, classes=[dict(name="A", archive_path="classes/A.class", sha256=sha, compiler_path="compiler/A.class", compiler_sha256=sha, module_id=":app", source_root_id="main", source_path="A.java", source_status="bound", class_id=str(jacoco_class_id(raw_class)), probe_count=2)])
        chain = dict(schema_version=1, build_id=self.build_id, variant="primaryDebug", modules=[":app"], source_before_sha256=hashlib.sha256(encoded(sources)).hexdigest(), source_after_sha256=hashlib.sha256(encoded(sources)).hexdigest(), transforms={}, dex_generated=[], instrumentation_exclusions={})
        bundle = {"source-index.json": encoded(sources), "class-index.json": encoded(classes), "build-chain.json": encoded(chain), "sources/A.java": source, "classes/A.class": raw_class, "compiler/A.class": raw_class}
        if not legacy:
            from ioscoverage.storage.android_build_proof import CORE, PROFILE
            sources['schema_version'] = classes['schema_version'] = 2
            sources['roots'][0]['gitlinks'] = {}
            classes['classes'][0].update(source_module_id=':app', source_mappings={}, artifact_origins=[])
            bundle['source-index.json'] = encoded(sources)
            bundle['class-index.json'] = encoded(classes)
            chain['source_before_sha256'] = chain['source_after_sha256'] = hashlib.sha256(encoded(sources)).hexdigest()
            scope = dict(format='android-source-scope/1', schema_version=1, git_sha=self.sha,
                app_module=':app', variant=manifest['variant'], application_id=manifest['application_id'], toolchain=manifest['toolchain'],
                exporter=dict(init_sha256='1'*64, normalizer_sha256='2'*64), app_inputs_complete=True, limitations=[],
                roots=[dict(source_root_id='main',kind='main',commit=self.sha)],
                components=[dict(module_id=':app',source_root_id='main',commit=self.sha,name=manifest['variant'],
                    variant=manifest['variant'],role='app_source',source_sets=[dict(name='effective-java',roots=['A.java'])],
                    files=[dict(path='A.java',sha256=sources['files'][0]['sha256'])])],
                compiler_inputs=[{k:s[k] for k in ('source_root_id','module_id','path','sha256')} for s in sources['files']])
            bundle['source-scope.json'] = encoded(scope)
            chain.update(schema_version=3, source_scope_sha256=hashlib.sha256(bundle['source-scope.json']).hexdigest(),
                pipeline=dict(toolchain=manifest['toolchain'],plugins=[
                    dict(type='coverage-engine-profile:'+PROFILE, filename='org.jacoco.core-0.8.16-asm-bounds-v1.jar', sha256=CORE),
                    dict(type='coverage-engine-installation:'+PROFILE, filename='engine.json', sha256='1'*64)],artifacts=[],
                    modules=[dict(module_id=':app',namespace=None,variant=manifest['variant'],source_root_id='main',commit=self.sha)]))
            bundle['build-chain.json'] = encoded(chain)
        identity = {k:v for k,v in manifest.items() if k not in {"scope_policy", "toolchain", "artifacts"}}
        apk = {"assets/coverage/build.json": encoded(identity), "AndroidManifest.xml": binary_manifest(), "classes.dex": dex_fixture(jacoco_class_id(raw_class))}
        if mutate:
            mutate(apk, bundle)
        values = dict(apk=zipped(apk), analysis_bundle=zipped(bundle))
        manifest["artifacts"] = {role: dict(filename="app.apk" if role == "apk" else "analysis_bundle.zip", size=len(raw), sha256=hashlib.sha256(raw).hexdigest()) for role,raw in values.items()}
        return {role: (manifest["artifacts"][role]["filename"], io.BytesIO(raw)) for role,raw in values.items()}

    def metadata(self, **overrides):
        result = dict(schema_version=2, platform="android", profile_format="jacoco_exec", application_id="com.example.app", variant="primaryDebug", jacoco_version="0.8.16", run_id=str(uuid.uuid4()), cycle_id=self.cycle["id"], build_id=self.build_id, device_id=str(uuid.uuid4()), process_id=12, launch_id=str(uuid.uuid4()), captured_at="2026-01-01T00:00:00Z")
        result.update(overrides)
        return result

    def upload(self, metadata, payload=bytes.fromhex("01c0c01007") + b"\x10\0\x07session" + b"\0" * 16):
        return self.store.save_run(metadata, hashlib.sha256(payload).hexdigest(), metadata["run_id"] + ".exec", io.BytesIO(payload), 1000)

    def test_registry_worker_roundtrip_and_strict_fields(self):
        self.assertEqual(self.registry.to_document(), self.registry_doc)
        self.assertEqual(ProjectRegistry.from_document(self.registry.to_document()).to_document(), self.registry_doc)
        for field,value in (("coverage_engine", "llvm"), ("platform", "other"), ("allowed_bundle_ids", ["x"]), ("compiler_repository_names", ["x"]), ("command", "x")):
            doc = copy.deepcopy(self.registry_doc); doc["projects"][0][field] = value
            with self.subTest(field=field), self.assertRaises(ProjectRegistryError):
                ProjectRegistry.from_document(doc)

    def test_pending_promotion_replay_conflict_and_no_macho(self):
        matching = self.metadata(); other = self.metadata(variant="alternateDebug")
        self.assertFalse(self.upload(matching)[0]["analyzable"])
        self.upload(other)
        manifest = self.manifest()
        registered, duplicate = self.store.register_build(manifest, self.artifacts(manifest), 1000000)
        self.assertFalse(duplicate); self.assertEqual(registered["pending_runs_promoted"], 1)
        self.assertNotIn("bundle_id", registered)
        self.assertEqual((self.store._build_directory(self.cycle["id"], self.build_id) / "artifacts/app.apk").stat().st_mode & 0o777, 0o600)
        self.assertTrue(self.store.get_run(matching["run_id"])["analyzable"])
        self.assertFalse(self.store.get_run(other["run_id"])["analyzable"])
        self.assertEqual(self.store.get_run(other["run_id"])["error_message"], "run_build_mismatch")
        self.assertTrue(self.upload(matching)[1])
        self.assertTrue(self.store.register_build(manifest, self.artifacts(manifest), 1000000)[1])
        changed = copy.deepcopy(manifest); changed["version_code"] = 2
        with self.assertRaises(CoverageStoreError):
            self.store.register_build(changed, self.artifacts(changed), 1000000)
        with self.assertRaises(CoverageStoreError):
            self.upload(self.metadata(variant="alternateDebug"))
        with sqlite3.connect(self.root / "db") as db:
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE builds SET platform='ios'")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("UPDATE runs SET payload_size=999")

    def test_archive_source_metadata_and_publication_failures(self):
        changes = [lambda a,b: a.update({"../escape": b"x"}),
                   lambda a,b: b.update({"sources/A.java": b"wrong"}),
                   lambda a,b: a.update({"assets/coverage/build.json": b"{}"})]
        for change in changes:
            manifest = self.manifest()
            with self.subTest(change=change), self.assertRaises(CoverageStoreError):
                self.store.register_build(manifest, self.artifacts(manifest, change), 1000000)
            self.assertIsNone(self.store._find_build(self.build_id))
        manifest = self.manifest(); artifacts = self.artifacts(manifest)
        with patch.object(self.store, "_insert_android_build", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.store.register_build(manifest, artifacts, 1000000)
        self.assertFalse(self.store._build_directory(self.cycle["id"], self.build_id).exists())
        self.store.register_build(manifest, self.artifacts(manifest), 1000000)

    def test_probe_count_must_equal_actual_get_probes_argument(self):
        def wrong_count(apk, bundle):
            index = json.loads(bundle["class-index.json"])
            index["classes"][0]["probe_count"] = 99999
            bundle["class-index.json"] = encoded(index)
        manifest = self.manifest()
        with self.assertRaises(CoverageStoreError):
            self.store.register_build(manifest, self.artifacts(manifest, wrong_count), 1000000)

    def test_build_and_run_resume_exact_post_rename_crash(self):
        metadata = self.metadata()
        with patch.object(self.store, "_insert_run", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.upload(metadata)
        self.assertIsNone(self.store._find_run(metadata["run_id"]))
        run, replay = self.upload(metadata)
        self.assertFalse(replay)
        manifest = self.manifest()
        with patch.object(self.store, "_insert_android_build", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.store.register_build(manifest, self.artifacts(manifest), 1000000)
        self.assertIsNone(self.store._find_build(self.build_id))
        build, replay = self.store.register_build(manifest, self.artifacts(manifest), 1000000)
        self.assertFalse(replay)
        self.assertEqual(build["pending_runs_promoted"], 1)
        self.assertTrue(self.store.get_run(run["id"])["analyzable"])
        self.assertTrue(self.upload(metadata)[1])

    def test_conflicting_orphan_and_corrupt_registered_input_are_retained(self):
        metadata = self.metadata()
        with patch.object(self.store, "_insert_run", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.upload(metadata)
        path = self.store._run_directory(self.cycle["id"], metadata["run_id"]) / "payload.exec"
        original = path.read_bytes()
        changed = dict(metadata, trigger_reason="different")
        with self.assertRaises(CoverageStoreError):
            self.upload(changed)
        self.assertEqual(path.read_bytes(), original)
        self.upload(metadata)
        path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        with self.assertRaises(CoverageStoreError):
            self.upload(metadata)
        self.assertTrue(path.exists())

    def test_android_input_and_generation_commit_atomically(self):
        manifest = self.manifest()
        self.store.register_build(manifest, self.artifacts(manifest), 1000000)
        metadata = self.metadata()
        states = self.store.analysis_state_store
        cycle = self.cycle["id"]
        states.request_analysis(cycle, "manual_retry")
        states.claim(cycle)
        states.complete_success(cycle, 1, success_document())
        previous = states.get_state(cycle)
        enqueue = AnalysisStateStore.request_in_transaction

        def interrupt(connection, *args):
            enqueue(connection, *args)
            self.assertEqual(connection.execute("SELECT requested_generation FROM cycle_analysis_states").fetchone()[0], 2)
            raise sqlite3.OperationalError("interrupted before commit")

        with patch.object(AnalysisStateStore, "request_in_transaction", side_effect=interrupt):
            with self.assertRaisesRegex(sqlite3.OperationalError, "interrupted before commit"):
                self.upload(metadata)
        self.assertIsNone(self.store._find_run(metadata["run_id"]))
        self.assertFalse(self.store._run_directory(cycle, metadata["run_id"]).exists())
        self.assertEqual(states.get_state(cycle), previous)
        self.assertFalse(self.upload(metadata)[1])
        self.assertTrue(self.upload(metadata)[1])
        result = states.get_state(cycle)
        self.assertEqual((result["status"], result["requested_generation"], result["latest_success_generation"]),
                         ("queued", 2, 1))

    def test_android_build_and_promotions_roll_back_after_enqueue_write(self):
        pending = [self.metadata(), self.metadata(), self.metadata(variant="alternateDebug")]
        for metadata in pending:
            self.assertEqual(self.upload(metadata)[0]["state"], "pending_build")
        manifest = self.manifest()
        states = self.store.analysis_state_store
        cycle = self.cycle["id"]
        previous = states.get_state(cycle)
        enqueue = AnalysisStateStore.request_in_transaction

        def interrupt(connection, *args):
            enqueue(connection, *args)
            self.assertEqual(connection.execute("SELECT requested_generation FROM cycle_analysis_states").fetchone()[0], 1)
            raise sqlite3.OperationalError("interrupted before commit")

        with patch.object(AnalysisStateStore, "request_in_transaction", side_effect=interrupt):
            with self.assertRaisesRegex(sqlite3.OperationalError, "interrupted before commit"):
                self.store.register_build(manifest, self.artifacts(manifest), 1000000)
        self.assertIsNone(self.store._find_build(self.build_id))
        self.assertFalse(self.store._build_directory(cycle, self.build_id).exists())
        for metadata in pending:
            run = self.store.get_run(metadata["run_id"])
            self.assertEqual((run["state"], run["analyzable"], run["error_message"]),
                             ("pending_build", False, "build_not_registered"))
        self.assertEqual(states.get_state(cycle), previous)

        build, duplicate = self.store.register_build(manifest, self.artifacts(manifest), 1000000)
        self.assertFalse(duplicate)
        self.assertEqual(build["pending_runs_promoted"], 2)
        for metadata in pending[:2]:
            self.assertTrue(self.store.get_run(metadata["run_id"])["analyzable"])
        self.assertEqual(self.store.get_run(pending[-1]["run_id"])["error_message"], "run_build_mismatch")
        self.assertTrue(self.store.register_build(manifest, self.artifacts(manifest), 1000000)[1])
        result = states.get_state(cycle)
        self.assertEqual((result["status"], result["requested_generation"], result["last_trigger"], result["latest_run_id"]),
                         ("queued", 1, "pending_runs_promoted", None))

    def test_caller_cannot_declare_instrumentation_exclusions(self):
        def mutation(apk, bundle):
            chain = json.loads(bundle["build-chain.json"])
            chain["instrumentation_exclusions"] = {"A": "caller-selected"}
            bundle["build-chain.json"] = encoded(chain)
        manifest = self.manifest()
        with self.assertRaises(CoverageStoreError):
            self.store.register_build(manifest, self.artifacts(manifest, mutation), 1000000)

    def test_restart_claims_generation_committed_before_http_wakeup(self):
        from ioscoverage.analysis.scheduler import AnalysisScheduler
        from ioscoverage.analysis.orchestrator import CycleAnalysisOrchestrator
        from ioscoverage.analysis.single_build.analyzer import AnalysisConfiguration
        import time
        manifest = self.manifest()
        self.store.register_build(manifest, self.artifacts(manifest), 1000000)
        metadata = self.metadata()
        self.upload(metadata)  # No HTTP notification or live scheduler exists yet.
        states = AnalysisStateStore(self.root / "db")
        configuration = AnalysisConfiguration(self.root / "db", self.root / "data", self.root / "analysis/single-build", project_registry=self.registry)
        scheduler = AnalysisScheduler(states, lambda: CycleAnalysisOrchestrator(configuration))
        scheduler.start()
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                state = states.get_state(self.cycle["id"])
                if state["status"] == "failed":
                    break
                time.sleep(.01)
            self.assertEqual(state["error_code"], "android_analysis_not_available")
            self.assertEqual(state["requested_generation"], 1)
            self.upload(metadata)
            self.assertEqual(states.get_state(self.cycle["id"])["requested_generation"], 1)
        finally:
            self.assertTrue(scheduler.shutdown(5))

    def test_bad_exec_budget_and_metadata_do_not_publish(self):
        for payload in (b"", b"wrong", bytes.fromhex("01c0c01006")):
            with self.assertRaises(CoverageStoreError):
                self.upload(self.metadata(), payload)
        metadata = self.metadata(aggregation={})
        with self.assertRaises(CoverageStoreError):
            self.upload(metadata)
        with self.assertRaises(CoverageStoreError):
            self.upload(self.metadata(), b"x" * 1001)

    def test_dex_class_and_probe_identity_mismatch_rejected(self):
        def wrong_class_id(apk, bundle):
            index = json.loads(bundle["class-index.json"])
            index["classes"][0]["class_id"] = "0"
            bundle["class-index.json"] = encoded(index)
        def wrong_dex_id(apk, bundle):
            raw = bytearray(apk["classes.dex"]); index = raw.index(b"\x18\x02") + 2; raw[index] ^= 1
            raw[12:32] = hashlib.sha1(raw[32:]).digest()
            struct.pack_into("<I", raw, 8, zlib.adler32(raw[12:]) & 0xffffffff)
            apk["classes.dex"] = bytes(raw)
        for mutation in (wrong_class_id, wrong_dex_id):
            manifest = self.manifest()
            with self.subTest(mutation=mutation), self.assertRaises(CoverageStoreError):
                self.store.register_build(manifest, self.artifacts(manifest, mutation), 1000000)
            self.assertIsNone(self.store._find_build(self.build_id))

    def test_cleanup_retains_android_inputs(self):
        from ioscoverage.runtime import RuntimePaths
        from ioscoverage.lifecycle.cleanup import RuntimeDataCleaner
        manifest = self.manifest()
        self.upload(self.metadata())
        self.store.register_build(manifest, self.artifacts(manifest), 1000000)
        paths = RuntimePaths.from_root(self.root)
        paths.prepare_directories()
        with sqlite3.connect(self.root / "db") as source, sqlite3.connect(paths.database) as destination:
            source.backup(destination)
        states = AnalysisStateStore(paths.database)
        generation = states.claim(self.cycle["id"])
        states.complete_failure(self.cycle["id"], generation, "engine_dispatch", "android_analysis_not_available", "not installed")
        before = {p: p.read_bytes() for p in (self.root / "data").rglob("*") if p.is_file()}
        result = RuntimeDataCleaner(paths).run(apply=True)
        self.assertEqual({p: p.read_bytes() for p in before}, before)

    def test_embedded_gitlink_snapshot_and_wrong_version(self):
        child = self.root / "child"
        subprocess.run(["git", "init", "-q", str(child)], check=True)
        (child / "A.java").write_bytes((self.repo / "A.java").read_bytes())
        subprocess.run(["git", "-C", str(child), "add", "A.java"], check=True)
        subprocess.run(["git", "-C", str(child), "-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "child"], check=True)
        child_sha = subprocess.check_output(["git", "-C", str(child), "rev-parse", "HEAD"], text=True).strip()
        subprocess.run(["git", "-C", str(self.repo), "update-index", "--add", "--cacheinfo", "160000," + child_sha + ",embedded"], check=True)
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=Test", "-c", "user.email=test@example.test", "commit", "-qm", "gitlink"], check=True)
        self.sha = subprocess.check_output(["git", "-C", str(self.repo), "rev-parse", "HEAD"], text=True).strip()
        def mutation(apk, bundle, wrong=False):
            sources = json.loads(bundle["source-index.json"])
            sources["roots"] = [dict(source_root_id="embedded", kind="embedded", commit="0" * 40 if wrong else child_sha, gitlink_path="embedded", gitlinks={})]
            sources["files"][0]["source_root_id"] = "embedded"
            bundle["source-index.json"] = encoded(sources)
            classes = json.loads(bundle["class-index.json"]); classes["classes"][0]["source_root_id"] = "embedded"
            bundle["class-index.json"] = encoded(classes)
            chain = json.loads(bundle["build-chain.json"])
            chain["source_before_sha256"] = chain["source_after_sha256"] = hashlib.sha256(bundle["source-index.json"]).hexdigest()
            chain['pipeline']['modules'][0].update(source_root_id='embedded',commit=child_sha)
            scope = json.loads(bundle['source-scope.json'])
            scope['roots'].append(dict(source_root_id='embedded',kind='embedded',commit=child_sha))
            scope['components'][0].update(source_root_id='embedded',commit=child_sha)
            scope['compiler_inputs'][0]['source_root_id'] = 'embedded'
            bundle['source-scope.json'] = encoded(scope)
            chain['source_scope_sha256'] = hashlib.sha256(bundle['source-scope.json']).hexdigest()
            bundle["build-chain.json"] = encoded(chain)
        manifest = self.manifest()
        with self.assertRaises(CoverageStoreError):
            self.store.register_build(manifest, self.artifacts(manifest, lambda a,b: mutation(a,b,True)), 1000000)
        self.store.register_build(manifest, self.artifacts(manifest, mutation), 1000000)

    def test_zip_duplicates_links_and_expansion_limits(self):
        import stat
        import warnings
        from ioscoverage.storage.android_bundle import read_archive, document
        path = self.root / "bad.zip"
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with ZipFile(path, "w") as archive:
                archive.writestr("duplicate", b"one"); archive.writestr("duplicate", b"two")
        with self.assertRaises(CoverageStoreError):
            read_archive(path, 1000)
        with ZipFile(path, "w") as archive:
            entry = ZipInfo("link"); entry.create_system = 3
            entry.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(entry, b"target")
        with self.assertRaises(CoverageStoreError):
            read_archive(path, 1000)
        with ZipFile(path, "w", compression=12) as archive:
            archive.writestr("unsupported", b"x")
        with self.assertRaises(CoverageStoreError):
            read_archive(path, 1000)
        with self.assertRaises(CoverageStoreError):
            document(b"[]", maximum_bytes=1)
        with self.assertRaises(CoverageStoreError):
            document(b"[" * 2000 + b"]" * 2000)
        path.write_bytes(zipped({"large": b"x" * 1001}))
        with self.assertRaises(CoverageStoreError):
            read_archive(path, 1000)

    def test_mixed_registry_database_ios_and_android_registration(self):
        doc = copy.deepcopy(self.registry_doc)
        ios = dict(project="ios", display_name="iOS", repository_path=str(self.repo), gitlab=dict(host="git.example.test", project_path="mobile/ios"), platform="ios", coverage_engine="llvm", allowed_bundle_ids=["com.example.ios"])
        doc["projects"].append(ios)
        registry = ProjectRegistry.from_document(doc)
        self.assertEqual([d.platform for d in ProjectRegistry.from_document(registry.to_document()).projects], ["android", "ios"])
        from types import SimpleNamespace
        validator = SimpleNamespace(validate=lambda paths, uuids, binary, stage, budget: uuids)
        store = CoverageStore(self.root / "db", self.root / "data", registry, validator)
        ios_cycle = store.create_cycle(dict(schema_version=1, project="ios", target_branch="main", base_sha=self.sha, head_sha=self.sha))
        raw = b"fixture-ios-boundary"
        descriptor = dict(filename="main.bin", sha256=hashlib.sha256(raw).hexdigest(), size=len(raw))
        dsym = dict(descriptor, filename="symbols.zip", archive_format="zip")
        manifest = dict(schema_version=1, build_id=str(uuid.uuid4()), cycle_id=ios_cycle["id"], git_sha=self.sha, target_sha_at_build=self.sha, merge_base_sha=self.sha, coverage_binary="main_executable", bundle_id="com.example.ios", app_version="1", bundle_version="1", xcode_version="26.3", swift_version="6", macho_uuids={name:[str(uuid.uuid4())] for name in ("main_executable","dsym")}, artifacts=dict(main_executable=descriptor, dsym=dsym))
        registered,_ = store.register_build(manifest, {"main_executable":("main.bin",io.BytesIO(raw)), "dsym":("symbols.zip",io.BytesIO(raw))}, 1000000)
        self.assertNotIn("platform", registered)
        android = self.manifest()
        self.store.register_build(android, self.artifacts(android), 1000000)
        self.assertEqual(store.analysis_state_store.get_state(ios_cycle["id"])["requested_generation"], 0)
        self.assertEqual(self.upload(self.metadata())[0]["state"], "uploaded")
        ios_metadata = {key: value for key, value in self.metadata().items() if key in (
            "run_id", "device_id", "process_id", "launch_id", "captured_at",
        )}
        ios_metadata.update(schema_version=1, cycle_id=ios_cycle["id"], build_id=manifest["build_id"])
        run, _ = store.save_run(ios_metadata, hashlib.sha256(raw).hexdigest(), ios_metadata["run_id"] + ".profraw", io.BytesIO(raw), 1000)
        self.assertTrue(run["analyzable"])
        with sqlite3.connect(self.root / "db") as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (9,))
            self.assertEqual(set(db.execute("SELECT cycle_id,requested_generation FROM cycle_analysis_states")),
                             {(ios_cycle["id"], 1), (self.cycle["id"], 1)})
            self.assertEqual(set(db.execute("SELECT platform,coverage_engine FROM builds")), {("ios","llvm"),("android","jacoco")})
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_historical_platform_cannot_be_reconfigured(self):
        doc = copy.deepcopy(self.registry_doc)
        definition = doc["projects"][0]
        definition.update(platform="ios", coverage_engine="llvm", allowed_bundle_ids=["com.example.app"])
        definition.pop("allowed_application_ids")
        with self.assertRaises(CoverageStoreError):
            CoverageStore(self.root / "db", self.root / "data", ProjectRegistry.from_document(doc), object())

    def test_android_generation_fails_explicitly_before_llvm(self):
        from ioscoverage.analysis.orchestrator import CycleAnalysisOrchestrator, CycleAnalysisOrchestrationError
        from ioscoverage.analysis.single_build.analyzer import AnalysisConfiguration
        configuration = AnalysisConfiguration(self.root / "db", self.root / "data", self.root / "analysis/single-build", project_registry=self.registry)
        analyzer = CycleAnalysisOrchestrator(configuration)
        with patch.object(analyzer, "_select_inputs", side_effect=AssertionError("LLVM dispatch")):
            with self.assertRaises(CycleAnalysisOrchestrationError) as raised:
                analyzer.analyze(self.cycle["id"])
        self.assertEqual(raised.exception.code, "android_analysis_not_available")


if __name__ == "__main__":
    unittest.main()
