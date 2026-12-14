"""Candidate-by-candidate dry runs and independent re-projection after isolation."""

import copy
import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from ioscoverage.analysis.android.publication import file_identity, identity, publish, write
from ioscoverage.analysis.mr_presentation import MergeRequestPresentation
from ioscoverage.integrations.git_repository import GitRepository
from ioscoverage.lifecycle.cleanup import RuntimeDataCleaner
from ioscoverage.storage.build_evidence import BuildEvidenceStore
from ioscoverage.storage.mr_line_state import MRLineState
from ioscoverage.storage.reports import CoverageReportStore
from tests.analysis import test_mr_presentation as git_fixtures
from tests.analysis.test_mr_line_state import line_signature
from tests.lifecycle import test_android_independent_cleanup as android_fixtures
from tests.lifecycle.test_runtime_cleanup import CleanupFixture


def read_compact_after_restart():
    """Subprocess entry using fresh Git, storage and projection owners."""
    request = json.load(sys.stdin)
    results = []
    for head in request["heads"]:
        started = time.perf_counter()
        store = MRLineState(Path(request["root"]), "fixture", request["cycle"], request["engine"])
        android = request["engine"] == "jacoco"
        build = request["build"]
        projector = MergeRequestPresentation(GitRepository(Path(request["git"])),
            SimpleNamespace(platform="android" if android else "ios", compiler_repository_names=()),
            SimpleNamespace(get_build=lambda key: build), store)
        diff = dict(base_sha=request["base"], start_sha=request["base"], head_sha=head)
        formal = dict(build_id=build["id"], details={}) if android else None
        results.append((projector.project(request["cycle"], diff, [], formal),
                        round((time.perf_counter() - started) * 1000, 2)))
    print(json.dumps(results))


class MREvidenceRetirementTests(unittest.TestCase):
    def setUp(self):
        self.git = git_fixtures.MRPresentationTests()
        self.git.setUp()
        self.addCleanup(self.git.tearDown)

    def projection(self, root, cycle, engine, build, head, read_evidence, *, publish=False):
        """Constructs fresh disk readers and measures the complete cold fixture projection."""
        started = time.perf_counter()
        evidence = read_evidence()
        retained = MRLineState(root, "fixture", cycle, engine)
        platform = "android" if engine == "jacoco" else "ios"
        projector = MergeRequestPresentation(self.git.repository,
            SimpleNamespace(platform=platform, compiler_repository_names=()),
            SimpleNamespace(get_build=lambda key: build if key == build["id"] else None), retained)
        published = dict(build_id=build["id"], details={}) if platform == "android" else None
        result = projector.project(cycle, dict(head_sha=head, start_sha=self.git.base, base_sha=self.git.base),
                                   evidence, published)
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        if publish:
            retained.publish()
        return result, elapsed

    def restart_compact_reader(self, root, cycle, engine, build, heads):
        """Read only compact state and fixed Git in a new process."""
        request = dict(root=str(root), cycle=cycle, engine=engine, build=build,
                       heads=heads, git=str(self.git.root), base=self.git.base)
        command = [sys.executable, "-c",
                   "from tests.lifecycle.test_mr_evidence_retirement import read_compact_after_restart; "
                   "read_compact_after_restart()"]
        child = subprocess.run(command, input=json.dumps(request), capture_output=True,
                               text=True, check=True, timeout=30)
        return json.loads(child.stdout)

    def assert_equivalent(self, before, after, path):
        self.assertEqual(line_signature(before, path), line_signature(after, path))
        self.assertEqual(before["summary"], after["summary"])
        self.assertEqual(before["files"], after["files"])

    def report(self, engine, root, cycle, measured):
        """Optional compact console report for this isolated acceptance run."""
        if os.environ.get("MR_RETIREMENT_METRICS") == "1":
            compact_bytes = sum(p.stat().st_size for p in (root / "mr-line-state" / cycle).glob("*.json"))
            print(json.dumps(dict(engine=engine, compact_bytes=compact_bytes, **measured), sort_keys=True))

    def test_llvm_candidate_remains_protected_but_its_mr_facts_survive_isolation(self):
        runtime = CleanupFixture()
        self.addCleanup(runtime.close)
        root, cycle = runtime.paths.analysis_dir, runtime.cycle_id
        source = self.git.original
        path = "File.swift"
        seed = self.git.make_evidence(self.git.a, source, misses=(2,))
        payload = seed["payload"]
        payload["data"][0]["functions"][0]["regions"] = [
            [1, 1, 1, 8, 2, 0, 0, 0], [2, 1, 2, 8, 1, 0, 0, 0],
            [2, 2, 2, 6, 0, 0, 0, 0], [3, 1, 3, 8, 0, 0, 0, 0]]
        build = dict(self.git.builds[seed["build_id"]], cycle_id=cycle, id=runtime.build_id,
                     manifest_sha256=runtime.manifest_sha, coverage_binary=runtime.coverage_binary)
        candidate_sha = "a" * 64
        candidate = runtime.single_dir.parent / candidate_sha
        shutil.copytree(runtime.single_dir, candidate)
        inputs = json.loads((candidate / "inputs.json").read_bytes())
        inputs["input_set_sha256"] = candidate_sha
        inputs["build"].update({key: build[key] for key in ("git_sha", "merge_base_sha", "target_sha_at_build")})
        runtime._write_json(candidate / "inputs.json", inputs)
        runtime._write_json(candidate / "llvm-cov-export.json", payload)
        summary = json.loads((candidate / "summary.json").read_bytes())
        runtime._write_json(candidate / "summary.json", dict(summary, input_set_sha256=candidate_sha))
        runtime._complete(candidate, "completion.json", "input_set_sha256", candidate_sha)
        pointers = BuildEvidenceStore(root)
        reference = pointers.publish(cycle, build["id"], candidate, database_path=runtime.paths.database)
        pointer = root / "build-evidence" / cycle / (build["id"] + ".json")

        def project(head, refs, publish=False):
            def read():
                report = CoverageReportStore(root, runtime.state_store)
                return report.get_mr_evidence(cycle, dict(orchestration_input_sha256=runtime.orchestration_sha), refs)
            return self.projection(root, cycle, "llvm", build, head, read, publish=publish)

        base, before_ms = project(self.git.a, [reference], publish=True)
        edits = self.git.commit({path: source.replace("execute_02()", "changed_02()")})
        restored = self.git.commit({path: source})
        expected = [base, project(edits, [reference])[0], project(restored, [reference])[0]]
        self.assertEqual([line_signature(base, path)[n] for n in (1, 2, 3)],
                         [("covered", False, False), ("uncovered", True, False), ("uncovered", False, True)])
        formal = CoverageReportStore(root, runtime.state_store).get_report(cycle)
        cleaner = RuntimeDataCleaner(runtime.paths)
        plan = cleaner.run()
        self.assertTrue(plan["dry_run"])
        candidate_bytes = sum(p.stat().st_size for p in candidate.iterdir() if p.is_file()) + pointer.stat().st_size
        hold = runtime.paths.root / "isolated-candidate"
        hold.mkdir()
        candidate.rename(hold / "result")
        pointer.rename(hold / "pointer.json")
        try:
            self.assertEqual(pointers.references(cycle), [])
            restarted = self.restart_compact_reader(root, cycle, "llvm", build, (self.git.a, edits, restored))
            after_ms = restarted[0][1]
            for before, (cold, _) in zip(expected, restarted):
                self.assert_equivalent(before, cold, path)
            self.assertEqual(CoverageReportStore(root, runtime.state_store).get_report(cycle), formal)
        finally:
            (hold / "result").rename(candidate)
            (hold / "pointer.json").rename(pointer)
        self.assertEqual(pointers.load(reference)[0], candidate)
        self.report("llvm", root, cycle, dict(candidate_bytes=candidate_bytes, eligible_candidate_bytes=0,
            existing_cleaner_planned_bytes=plan["planned_release_bytes"], cold_before_ms=before_ms,
            cold_after_ms=after_ms, disposition="retained_independent_publication"))

    def test_jacoco_dry_run_isolates_exact_candidate_and_checks_formal_dependency(self):
        runtime = android_fixtures.AndroidIndependentCleanupTests()
        self.addCleanup(runtime.doCleanups)
        runtime.setUp()
        paths, cycle = runtime.paths, runtime.cycle
        root = paths.analysis_dir
        path = "A.java"
        source = "class A { static int f() { return 0; } }\n// second\n// third\n"
        anchor = self.git.commit({path: source})
        edited = self.git.commit({path: source.replace("// second", "static int changed = 3;")})
        restored = self.git.commit({path: source})
        manifest = json.loads(runtime.snapshot["builds"][0]["manifest_json"])
        manifest.update(git_sha=anchor, merge_base_sha=self.git.base, target_sha_at_build=self.git.base,
                        process_scope="main", scope_policy="all-packaged-v1")
        manifest_path = paths.data_dir / "cycles" / cycle / "builds" / runtime.build / "manifest.json"
        manifest_path.unlink()
        write(manifest_path, manifest)
        runtime.snapshot["builds"][0].update(manifest_json=json.dumps(manifest), manifest_sha256=identity(manifest))
        build = dict(runtime.snapshot["builds"][0], git_sha=anchor, manifest=manifest)
        raw = json.loads((runtime.new / "line-evidence.json").read_bytes())
        raw["lines"][2].update(state="uncovered", missed=2)
        raw["lines"][2]["contributors"][0]["missed"] = 2
        shutil.rmtree(runtime.old)
        shutil.rmtree(runtime.new)
        common = dict(runtime.inputs, git_sha=anchor, merge_base_sha=self.git.base,
                      target_sha_at_build=self.git.base, manifest_sha256=identity(manifest))
        for nonce in range(1000):
            common["engine"] = dict(common["engine"], nonce=nonce)
            earlier, later = dict(common, runs=runtime.run_inputs), dict(common, runs=runtime.run_inputs[:1])
            if identity(earlier) < identity(later):
                break
        keeper = runtime.publish(earlier, {"line-evidence.json": raw})
        candidate = runtime.publish(later, {"line-evidence.json": raw})
        reference = next(item for item in runtime.refs() if item["input_set_sha256"] == candidate.name)
        plan = runtime.cleaner.run()
        self.assertEqual([item["relative"] for item in plan["candidates"]],
                         [str(candidate.relative_to(paths.root))])

        def project(head, reader, publish=False):
            return self.projection(root, cycle, "jacoco", build, head, reader, publish=publish)

        def raw_candidate():
            return [android_fixtures.load(CoverageReportStore(root, None), cycle, reference)]

        original, before_ms = project(anchor, raw_candidate, publish=True)
        self.assertEqual([line_signature(original, path)[n] for n in (1, 2, 3)],
                         [("covered", False, False), ("uncovered", True, False), ("uncovered", False, True)])
        expected = [project(sha, raw_candidate)[0] for sha in (edited, restored)]
        quarantine = paths.root / "isolated-candidate"
        candidate.rename(quarantine)
        try:
            self.assertEqual(len(runtime.refs()), 1)
            restarted = self.restart_compact_reader(root, cycle, "jacoco", build, (anchor, edited, restored))
            after_ms = restarted[0][1]
            for before, (cold, _) in zip((original, *expected), restarted):
                self.assert_equivalent(before, cold, path)
        finally:
            quarantine.rename(candidate)

        # An exact surviving formal-history reference vetoes the same candidate.
        inputs = dict(later, independent=False, historical_evidence=[dict(build_id=runtime.build,
            git_sha=anchor, input_sha=candidate.name, completion_sha=file_identity(candidate / "complete.json")["sha256"])])
        stage = paths.root / "staged-formal"
        stage.mkdir()
        write(stage / "inputs.json", inputs)
        formal = root / "cycle-coverage" / cycle / runtime.build / identity(inputs)
        publish(stage, formal, "cycle_input_set_sha256", identity(inputs))
        blocked = runtime.cleaner.run()
        self.assertFalse(blocked["candidates"])
        retained = next(entry for entry in blocked["retained"] if entry["reference"]["input_set_sha256"] == candidate.name)
        self.assertIn("formal_history_completion", retained["reasons"])
        formal.rename(paths.root / "isolated-formal")

        # Existing reviewed-plan cleanup is exercised only in this disposable runtime.
        plan = runtime.cleaner.run()
        released = runtime.cleaner.run(True, copy.deepcopy(plan))
        self.assertFalse(candidate.exists())
        self.assertTrue(keeper.exists())
        self.assertEqual(released["released_bytes"], plan["logical_bytes"])
        self.assertEqual(len(runtime.refs()), 1)

        def keeper_reader():
            store = CoverageReportStore(root, None)
            return store.get_mr_evidence(cycle, dict(coverage_engine="jacoco"), runtime.refs())

        self.assert_equivalent(original, project(anchor, keeper_reader)[0], path)
        self.report("jacoco", root, cycle, dict(candidate_bytes=plan["logical_bytes"],
            eligible_candidate_bytes=released["released_bytes"], cold_before_ms=before_ms,
            cold_after_ms=after_ms, disposition="exact_duplicate_removed_in_fixture"))
