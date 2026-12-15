"""Relocation keeps report bytes immutable and rejects altered path identities."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from ioscoverage.runtime import RuntimePaths
from ioscoverage.storage.analysis_paths import (
    relative_result_path, resolve_result_path, result_path_matches,
)
from ioscoverage.storage.analysis_state import AnalysisStateStore
from ioscoverage.storage.reports import CoverageReportError, CoverageReportStore
from ioscoverage.lifecycle.cleanup import RuntimeDataCleaner
from tests.lifecycle.test_runtime_cleanup import CleanupFixture


class AnalysisPathTests(unittest.TestCase):
    """Exercise both new references and actual legacy completion graphs."""

    def test_reference_validation_rejects_escape_and_alias_ambiguity(self):
        """Only fixed local layouts are resolved; historical roots are never read."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve() / "analysis"
            expected = root / "cycle-latest/cycle/digest"
            self.assertEqual(relative_result_path(root, expected), "cycle-latest/cycle/digest")
            for value in ("../analysis/cycle-latest/cycle/digest", "cycle-latest//cycle/digest",
                          "cycle-latest/./cycle/digest", "/tmp/unrelated/cycle/digest",
                          "/old/analysis/extra/analysis/cycle-latest/cycle/digest", "", None):
                with self.subTest(value=value):
                    self.assertFalse(result_path_matches(root, value, expected))
            self.assertEqual(resolve_result_path(root, "/old/analysis/cycle-latest/cycle/digest"), expected)
            root.mkdir()
            (root / "cycle-latest").symlink_to(Path(directory))
            self.assertFalse(result_path_matches(root, "cycle-latest/cycle/digest", expected))

    def test_moved_legacy_graph_still_reads_and_plans_cleanup(self):
        """Move a real report graph with absolute pointers without rewriting bytes."""
        fixture = CleanupFixture()
        self.addCleanup(fixture.close)
        with tempfile.TemporaryDirectory() as directory:
            moved = Path(directory) / "runtime"
            source = fixture.paths.root
            original = {p.relative_to(source): p.read_bytes()
                        for p in fixture.paths.analysis_dir.rglob("*") if p.is_file()}
            shutil.copytree(source, moved)
            shutil.rmtree(source / "analysis")
            paths = RuntimePaths.from_root(moved)
            report = CoverageReportStore(paths.analysis_dir, AnalysisStateStore(paths.database))
            self.assertEqual(report.get_report(fixture.cycle_id)["summary"]["covered"], 1)
            plan = RuntimeDataCleaner(paths).run(apply=False)
            self.assertIsInstance(plan, dict)
            for relative, payload in original.items():
                self.assertEqual((moved / relative).read_bytes(), payload)

    def test_relative_pointers_preserve_exact_target_validation(self):
        """Report readers accept relative references only for the selected identity."""
        fixture = CleanupFixture()
        self.addCleanup(fixture.close)
        results_path = fixture.orchestration_dir / "results.json"
        results = json.loads(results_path.read_text())
        for entry in [*results["single_build_results"], results["current_diff_result"], results["cycle_coverage_result"]]:
            entry["output_directory"] = relative_result_path(
                fixture.paths.analysis_dir, Path(entry["output_directory"]))
        # Fixture publication writes matching completion hashes just as the producer does.
        fixture._write_json(results_path, results)
        fixture._complete(fixture.orchestration_dir, "complete.json",
                          "orchestration_input_sha256", fixture.orchestration_sha)
        store = CoverageReportStore(fixture.paths.analysis_dir, fixture.state_store)
        self.assertEqual(store.get_report(fixture.cycle_id)["summary"]["covered"], 1)
        results["cycle_coverage_result"]["output_directory"] += "0"
        fixture._write_json(results_path, results)
        fixture._complete(fixture.orchestration_dir, "complete.json",
                          "orchestration_input_sha256", fixture.orchestration_sha)
        with self.assertRaises(CoverageReportError):
            store.get_report(fixture.cycle_id)
