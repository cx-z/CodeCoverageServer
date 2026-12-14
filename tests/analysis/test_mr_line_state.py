"""Persistent MR decisions with reusable fixed-source identity across engines."""

import copy
import hashlib
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from ioscoverage.analysis.mr_presentation import MergeRequestPresentation
from ioscoverage.storage.mr_line_state import MRLineState
from tests.analysis import test_mr_presentation as git_fixtures


def line_signature(snapshot, path):
    detail = next(item for item in snapshot["details"].values() if item["file"]["repo_relative_path"] == path)
    return {row["new_line_number"]: (row["state"], bool(row.get("partially_covered")),
                                    bool(row.get("_mark_evidence"))) for row in detail["lines"]}


class MRLineStateTests(unittest.TestCase):
    def setUp(self):
        self.git = git_fixtures.MRPresentationTests()
        self.git.setUp()
        self.addCleanup(self.git.tearDown)
        self.analysis = self.git.root / ".git" / "coverage-fixture"

    def view(self, head, engine, evidence=(), published=None, *, publish=True):
        store = MRLineState(self.analysis, "fixture", self.git.cycle, engine)
        definition = SimpleNamespace(platform="android" if engine == "jacoco" else "ios",
                                     compiler_repository_names=())
        coverage = SimpleNamespace(get_build=self.git.builds.__getitem__)
        projector = MergeRequestPresentation(self.git.repository, definition, coverage, store)
        diff = dict(base_sha=self.git.base, start_sha=self.git.base, head_sha=head)
        result = projector.project(self.git.cycle, diff, evidence, published)
        if publish:
            store.publish()
        return result, store

    def llvm(self, sha, source):
        item = self.git.make_evidence(sha, source)
        item["payload"]["data"][0]["functions"][0]["regions"] = [
            [1, 1, 1, 8, 2, 0, 0, 0], [2, 1, 2, 8, 1, 0, 0, 0],
            [2, 2, 2, 5, 0, 0, 0, 0], [3, 1, 3, 8, 0, 0, 0, 0]]
        return item

    def android(self, sha, path):
        item = self.git.make_evidence(sha, "execute();\n")
        build = self.git.builds[item["build_id"]]
        build["manifest"] = dict(variant="debug", application_id="fixture", process_scope="main",
                                 scope_policy="all-packaged-v1", jacoco_version="0.8.16")
        item["inputs"] = dict(cycle_id=self.git.cycle, build_id=build["id"],
                              manifest_sha256=build["manifest_sha256"])
        item["payload"] = dict(coverage_engine="jacoco",
            source_bindings={path: dict(source_root_id="main", module_id=":app")},
            lines={(path, number): dict(line=number, state="covered" if not missed else "uncovered",
                         covered=covered, missed=missed, source_root_id="main")
                   for number, covered, missed in ((1, 2, 0), (2, 1, 1), (3, 0, 2), (4, 0, 0))})
        return item, dict(build_id=build["id"], details={}, source_bindings=item["payload"]["source_bindings"])

    def test_both_engines_keep_coverage_partial_and_zero_through_copy_edit_delete_restore(self):
        for engine, path in (("llvm", "File.swift"), ("jacoco", "Model.java")):
            with self.subTest(engine=engine):
                expected = {1: ("covered", False, False), 2: ("uncovered", True, False),
                            3: ("uncovered", False, True),
                            4: ("not_measurable" if engine == "llvm" else "uncovered", False, False)}
                source = "executeFirst();\nexecuteSecond();\nexecuteThird();\nuntested();\n"
                head = self.git.commit({path: source})
                if engine == "llvm":
                    item, formal = self.llvm(head, source), None
                else:
                    item, formal = self.android(head, path)
                initial, state = self.view(head, engine, [item], formal)
                self.assertEqual(line_signature(initial, path), expected)
                self.assertTrue(state.pending)
                # Each view constructs a new reader and projector, with no previous in-memory result.
                same, repeated = self.view(head, engine, [item], formal)
                self.assertEqual(line_signature(same, path), expected)
                self.assertFalse(repeated.pending)
                zero = copy.deepcopy(item)
                if engine == "llvm":
                    for region in zero["payload"]["data"][0]["functions"][0]["regions"]:
                        region[4] = 0
                else:
                    for row in zero["payload"]["lines"].values():
                        row.update(covered=0, missed=row["covered"] + row["missed"], state="uncovered")
                self.assertEqual(line_signature(self.view(head, engine, [zero], formal)[0], path), expected)

                other = self.git.commit({"Other.txt": "unrelated\n"})
                restored, _ = self.view(other, engine, [], formal)
                self.assertEqual(line_signature(restored, path), expected)
                self.assertAlmostEqual(next(d["file"] for d in restored["details"].values()
                    if d["file"]["repo_relative_path"] == path)["changed_line_coverage_percent"], 100 / (3 if engine == "llvm" else 4))

                renamed = "Renamed" + (".swift" if engine == "llvm" else ".java")
                (self.git.root / path).rename(self.git.root / renamed)
                shifted = self.git.commit({renamed: "\n" + source, "Copy" + renamed: source + "different();\n"})
                # The copy is a competing destination, so the original rename cannot lend its hits.
                unclear = self.view(shifted, engine, [], formal)[0]
                self.assertNotIn("covered", [row[0] for row in line_signature(unclear, "Copy" + renamed).values()])
                (self.git.root / ("Copy" + renamed)).unlink()
                clean_rename = self.git.commit({})
                shifted_rows = line_signature(self.view(clean_rename, engine, [], formal)[0], renamed)
                self.assertEqual({number: shifted_rows[number + 1] for number in expected}, expected)
                edited = self.git.commit({renamed: source.replace("executeSecond", "replacement")
                                                         .replace("executeThird();\n", "")})
                row = line_signature(self.view(edited, engine, [], formal)[0], renamed)[2]
                self.assertEqual(row, ("uncovered", False, False))
                (self.git.root / renamed).unlink()
                gone = self.git.commit({})
                # A deleted new-side file has no rows or file selection in the MR.
                self.assertNotIn(renamed, {f["repo_relative_path"] for f in self.view(gone, engine, [], formal)[0]["files"]})
                returned = self.git.commit({path: source})
                self.assertEqual(line_signature(self.view(returned, engine, [], formal)[0], path), expected)

    def test_ambiguous_history_cannot_veto_other_partial_or_expand_unknown(self):
        old = self.git.commit({"File.swift": "execute();\nexecute();\n"})
        older = self.llvm(old, "execute();\nexecute();\n")
        # The shorter snapshot uses its own valid regions.
        older["payload"]["data"][0]["functions"][0]["regions"].pop()
        current_source = "execute();\nexecute();\nexecute();\n"
        head = self.git.commit({"File.swift": current_source})
        current = self.llvm(head, current_source)
        baseline, _ = self.view(head, "llvm", [older], publish=False)
        self.assertEqual((baseline["summary"]["unknown"], baseline["summary"]["uncovered"]), (0, 3))
        union, _ = self.view(head, "llvm", [older, current])
        self.assertEqual(line_signature(union, "File.swift")[2], ("uncovered", True, False))

    def test_llvm_segments_replace_only_recomputable_legacy_partials(self):
        path = "File.swift"
        source = ("func parse(_ hasData: Bool) -> Int? {\n"
                  "    guard hasData else {\n"
                  "        reportMissingData()\n"
                  "        return nil\n"
                  "    }\n"
                  "    return 42\n"
                  "}\n")
        sha = self.git.commit({path: source})
        legacy = self.git.make_evidence(sha, source)
        data = legacy["payload"]["data"][0]
        data["functions"][0]["regions"] = [
            [1, 37, 7, 2, 2, 0, 0, 0], [2, 24, 5, 6, 0, 0, 0, 0],
            [5, 6, 6, 14, 2, 0, 0, 0],
        ]
        legacy_view, _ = self.view(sha, "llvm", [legacy])
        self.assertEqual(line_signature(legacy_view, path)[4], ("uncovered", True, False))
        compact_only, _ = self.view(sha, "llvm")
        self.assertEqual(line_signature(compact_only, path)[4], ("uncovered", True, False))

        origin = {key: legacy[key] for key in ("build_id", "input_set_sha256")}
        formal_lines = [
            dict(new_line_number=number, source_text=source.splitlines()[number - 1], state="uncovered",
                 regions=[dict(covered=True, count=2, source=origin), dict(covered=False, count=0)])
            for number in (2, 3, 4)
        ]
        published = dict(build_id=legacy["build_id"], details={
            "file": dict(file=dict(repo_relative_path=path), lines=formal_lines)})
        raw = copy.deepcopy(legacy)
        raw["payload"]["data"][0]["files"][0]["segments"] = [
            [1, 37, 2, True, True, False], [2, 24, 0, True, True, False],
            [5, 6, 2, True, True, False], [6, 14, 2, True, False, False],
            [7, 2, 0, False, False, False],
        ]
        corrected, batch = self.view(sha, "llvm", [raw], published)
        signature = line_signature(corrected, path)
        self.assertEqual([signature[i] for i in (2, 3, 4, 6)], [
            ("uncovered", True, False), ("uncovered", False, True),
            ("uncovered", False, True), ("covered", False, False),
        ])
        self.assertEqual(set().union(*batch.pending.values()),
                         {(2, "llvm_partial"), (3, "llvm_zero"), (4, "llvm_zero")})
        restarted, reopened = self.view(sha, "llvm", [raw], published)
        self.assertEqual(line_signature(restarted, path), signature)
        self.assertFalse(reopened.pending)
        compact_corrected, _ = self.view(sha, "llvm")
        self.assertEqual(line_signature(compact_corrected, path), signature)

        unmatched_formal = copy.deepcopy(published)
        unmatched_formal["details"]["file"]["lines"][2]["regions"][0]["source"]["input_set_sha256"] = "d" * 64
        fallback, _ = self.view(sha, "llvm", [raw], unmatched_formal, publish=False)
        self.assertEqual(line_signature(fallback, path)[4], ("uncovered", True, False))

        # Another Build at the same Git SHA has its own independent actual hit.
        other = self.git.make_evidence(sha, source)
        other["payload"] = copy.deepcopy(raw["payload"])
        other_data = other["payload"]["data"][0]
        other_data["files"][0]["segments"].insert(2, [4, 9, 1, True, True, False])
        other_data["functions"][0]["regions"].append([4, 9, 4, 19, 1, 0, 0, 0])
        combined, _ = self.view(sha, "llvm", [raw, other], published)
        self.assertEqual(line_signature(combined, path)[4], ("uncovered", True, False))
        persisted_partial, _ = self.view(sha, "llvm")
        self.assertEqual(line_signature(persisted_partial, path)[4], ("uncovered", True, False))
        other_data["files"][0]["segments"][1][2] = 1
        other_data["functions"][0]["regions"][1][4] = 1
        complete, _ = self.view(sha, "llvm", [raw, other], published)
        self.assertEqual(line_signature(complete, path)[4], ("covered", False, False))

    def test_llvm_segments_respect_byte_columns_and_gap_restore(self):
        from ioscoverage.analysis.mapping.llvm_line_counts import effective_line_counts

        source = ["  gap", "  ä();", "  return nil", "  test else {"]
        segments = [
            [1, 3, 8, True, True, False], [1, 6, 8, True, False, True],
            [2, 3, 0, True, True, False], [2, 7, 8, True, False, False],
            [3, 1, 0, True, True, False], [4, 1, 8, True, True, False],
            [4, 13, 0, True, True, False],
        ]
        self.assertEqual(effective_line_counts(segments, source, {2, 3, 4}),
                         {2: (False, True), 3: (False, True), 4: (True, True)})
        segments[3][1] = 9  # beyond the last byte and legal end column
        self.assertEqual(effective_line_counts(segments, source, {2, 3, 4}), {})

    def test_llvm_uninstrumented_build_file_keeps_its_denominator_exclusion(self):
        path = "test_driver.py"
        source = "check_first()\ncheck_second()\n"
        anchor = self.git.commit({path: source})
        item = self.llvm(anchor, self.git.original)
        latest = self.git.commit({"new_source.swift": "new_code()\n"})
        before, _ = self.view(latest, "llvm", [item])
        gray = {1: ("not_measurable", False, False), 2: ("not_measurable", False, False)}
        self.assertEqual(line_signature(before, path), gray)
        self.assertEqual(line_signature(before, "new_source.swift")[1], ("uncovered", False, False))
        restored, _ = self.view(latest, "llvm")
        self.assertEqual(line_signature(restored, path), gray)
        edited = self.git.commit({path: source.replace("check_second", "different")})
        after, _ = self.view(edited, "llvm")
        self.assertEqual(line_signature(after, path), {1: gray[1], 2: ("uncovered", False, False)})

    def test_atomic_failure_retry_overlap_and_damaged_batch_fallback(self):
        source = "executeFirst();\nexecuteSecond();\nexecuteThird();\n"
        sha = self.git.commit({"File.swift": source})
        real = self.llvm(sha, source)
        result, early = self.view(sha, "llvm", [real], publish=False)
        upgraded = copy.deepcopy(real)
        upgraded["payload"]["data"][0]["functions"][0]["regions"].pop(2)
        _, late = self.view(sha, "llvm", [upgraded], publish=False)
        with patch("ioscoverage.storage.mr_line_state.os.replace", side_effect=OSError("injected")):
            with self.assertRaises(OSError):
                early.publish()
        self.assertFalse(early.discover())
        self.assertFalse(list(early.directory.iterdir()))
        later_digest, = late.publish()
        old_digest, = early.publish()
        self.assertEqual(early.publish(), (old_digest,))
        restarted, _ = self.view(sha, "llvm")
        self.assertEqual(line_signature(restarted, "File.swift")[2], ("covered", False, False))
        self.assertEqual(line_signature(result, "File.swift")[2], ("uncovered", True, False))
        (late.directory / (later_digest + ".json")).write_text("{}")
        with self.assertLogs("ioscoverage.storage.mr_line_state", "WARNING") as logs:
            fallback, _ = self.view(sha, "llvm")
        self.assertIn(f"reason=checksum digest={later_digest}", logs.output[0])
        self.assertTrue(fallback["retryable"])
        self.assertEqual(line_signature(fallback, "File.swift"), line_signature(result, "File.swift"))


    def test_policy_upgrade_and_io_failures_have_distinct_diagnostics(self):
        base = MRLineState(self.analysis, "fixture", self.git.cycle, "llvm")
        base.directory.mkdir(parents=True)
        old = json.dumps({"identity": {**base.identity, "policy": "mr-line-state/42"}, "files": []}).encode()
        digest = hashlib.sha256(old).hexdigest()
        path = base.directory / (digest + ".json")
        path.write_bytes(old)
        reader = MRLineState(self.analysis, "fixture", self.git.cycle, "llvm")
        with self.assertLogs("ioscoverage.storage.mr_line_state", "WARNING") as log:
            self.assertEqual(reader.load(), {})
        self.assertIn(f"reason=unsupported_policy digest={digest}", log.output[0])
        self.assertFalse(reader.retryable)
        path.unlink()
        with self.assertLogs("ioscoverage.storage.mr_line_state", "WARNING") as log:
            self.assertEqual(reader.load(), {})
        self.assertIn(f"reason=io digest={digest}", log.output[0])
        self.assertTrue(reader.retryable)

    def test_failure_after_rename_leaves_publication_retryable(self):
        source = "executeFirst();\nexecuteSecond();\nexecuteThird();\n"
        sha = self.git.commit({"File.swift": source})
        real = self.llvm(sha, source)
        _, store = self.view(sha, "llvm", [real], publish=False)
        sync = store._sync_directory

        def fail_batch_directory(path):
            if path == store.directory:
                raise OSError("directory sync failed")
            sync(path)

        with patch.object(store, "_sync_directory", side_effect=fail_batch_directory):
            with self.assertRaises(OSError):
                store.publish()
        self.assertEqual(store.discover(), ())
        self.view(sha, "llvm", [real])
        self.assertEqual(len(store.discover()), 1)
