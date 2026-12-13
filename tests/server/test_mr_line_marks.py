"""Cycle line marks through HTTP, SQLite, fixed Git and verified evidence."""
import copy
import hashlib
import logging
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ioscoverage.analysis.mr_presentation import counts, exclude_snapshot_non_executable
from ioscoverage.integrations.git_repository import GitRepositoryError
from ioscoverage.runtime import RuntimePaths
from ioscoverage.storage.reports import CoverageReportError
from ioscoverage.server.bootstrap import create_server
from ioscoverage.server.mr_mark_observer import RECOVERY_BATCH_SIZE
from ioscoverage.server.repository_sync import RepositorySyncService
from tests.analysis import test_mr_presentation as git_fixtures
from tests.helpers import project_registry
from tests.server import test_gitlab_coverage_resolver as gitlab_fixtures
from tests.server import test_multi_user_auth as http_fixtures


class MRLineMarksHTTPTests(unittest.TestCase):
    """Exercises normal writes and reconciliation without touching runtime data."""

    request = http_fixtures.MultiUserHTTPTests.request
    register = http_fixtures.MultiUserHTTPTests.register
    submit_mr = http_fixtures.MultiUserHTTPTests.submit_mr

    def setUp(self):
        git = self.git = git_fixtures.MRPresentationTests()
        git.setUp()
        self.addCleanup(git.tearDown)
        self.registry = project_registry(git.root, host="git.example.com", project_path="mobile/example-app")
        runtime = tempfile.TemporaryDirectory()
        self.addCleanup(runtime.cleanup)
        self.server = None
        self.addCleanup(self.stop_server)
        self.runtime = RuntimePaths.from_root(Path(runtime.name))
        self.gitlab = gitlab_fixtures.FakeGitLabClient(self.registry)
        self.show("120", git.a)
        self.gitlab.fetch_latest_version = lambda url: {"id": self.version, "diff": self.diff}
        self.gitlab.fetch_version_refs = lambda url, version: self.diff if version == self.version else None
        self.operator = "operator-token-value"
        self.logger = logging.getLogger("mark-test")
        self.logger.addHandler(logging.NullHandler())
        self.report_store = None
        self.start_server()
        _, self.cookie = self.register("report-author")
        _, self.other_cookie = self.register("second-author")
        _, self.outsider = self.register("outsider-user")
        status, _, body = self.submit_mr(self.cookie)
        self.assertIn(status, (200, 201), body)
        status, _, body = self.submit_mr(self.other_cookie)
        self.assertIn(status, (200, 201), body)
        git.cycle = self.cycle_id = body["cycle"]["id"]
        self.url = "/api/v1/cycles/" + self.cycle_id
        self.path = "File.swift"
        self.miss = self.make_export(hit=0)
        self.evidence = []
        self.rows = [
            dict(new_line_number=i, source_text=line, coverage_source="none", state="uncovered",
                 regions=[dict(count=0, covered=False)])
            for i, line in enumerate(git.original.splitlines(), 1)
        ]
        self.rows[1].update(regions=[dict(count=1, covered=True), dict(count=0, covered=False)])
        self.rows[2].update(state="not_measurable", regions=[])
        self.rows[3].update(state="unknown", regions=[])
        self.rows[4].update(state="covered", regions=[dict(count=1, covered=True)])
        self.rows[5].update(regions=[])
        self.file_id = hashlib.sha256(self.path.encode()).hexdigest()
        summary = counts(self.rows, coverage_available=True)
        file = dict(summary, file_id=self.file_id, repo_relative_path=self.path)
        self.strict = dict(files=[file], summary=summary, details={self.file_id: dict(file=file, lines=self.rows)})
        state_store = self.server.config.analysis_state_store
        state_store.request_analysis(self.cycle_id, "manual_retry")
        state_store.claim(self.cycle_id)
        state_store.complete_success(self.cycle_id, 1, {
            "orchestration_input_sha256": "a"*64, "cycle_input_set_sha256": "b"*64,
            "current_build_id": self.miss["build_id"], "output_directory": str(git.root),
            "summary": summary,
        })
        state = state_store.get_state(self.cycle_id)
        formal = dict(cycle_id=self.cycle_id, current_build_id=self.miss["build_id"],
                      generation=state["latest_success_generation"], orchestration_input_sha256="a"*64,
                      cycle_input_set_sha256="b"*64, summary=summary)
        self.report_store = SimpleNamespace(
            get_report=lambda cycle: formal,
            get_file=lambda cycle, file_id: self.strict["details"][file_id],
            get_mr_report_snapshot=lambda cycle, report: self.strict,
            discover_mr_evidence_references=lambda cycle, report: [
                {"build_id": item["build_id"]} for item in self.evidence],
            get_mr_evidence_references=lambda cycle, report, discovered=None: (
                self.report_store.discover_mr_evidence_references(cycle, report)
                if discovered is None else discovered),
            get_mr_evidence=lambda cycle, report, refs: self.evidence)
        self.configure_reports()

    def start_server(self):
        self.server = create_server("127.0.0.1", 0, self.operator, self.runtime, self.registry,
            logger=self.logger, gitlab_mr_client=self.gitlab, anonymous_read=True,
            enable_repository_sync=False, start_analysis_scheduler=False)
        if self.report_store is not None:
            self.configure_reports()
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def stop_server(self):
        if self.server is not None:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(timeout=2)
            self.server = None

    def configure_reports(self):
        self.resolver = self.server.config.merge_request_coverage_resolver
        self.resolver.coverage_store.get_build = self.git.builds.__getitem__
        self.resolver.report_store = self.report_store

    def show(self, version, head, base=None):
        self.version = version
        self.diff = dict(base_sha=base or self.git.base, start_sha=base or self.git.base, head_sha=head)
        self.gitlab.merge_request = replace(self.gitlab.merge_request, **self.diff)

    def make_export(self, hit, *, partial=False):
        evidence = self.git.make_evidence(self.git.a, self.git.original, misses=(1,) if partial else ())
        evidence["payload"]["data"][0]["functions"][0]["regions"][0][4] = hit
        return evidence

    def view(self, cookie=None):
        status, _, result = self.request("GET", self.url + "/mr-presentation", cookie=cookie or self.cookie)
        self.assertEqual(status, 200, result)
        return result

    def detail(self, view, path=None):
        file_id = hashlib.sha256((path or self.path).encode()).hexdigest()
        status, _, result = self.request("GET", self.url + "/mr-presentation?page_version=" +
            view["page_version"] + "&presentation_id=" + view["presentation_id"] + "&file_id=" + file_id)
        self.assertEqual(status, 200, result)
        return result

    def action(self, view, *, path=None, line=1, annotation=None):
        action = dict(action="revoke" if annotation else "mark", page_version=view["page_version"],
                      presentation_id=view["presentation_id"], file_id=hashlib.sha256(
                          (path or self.path).encode()).hexdigest(), line=line)
        if annotation:
            action["annotation_id"] = annotation
        return action

    def write(self, payload, expected=200, **auth):
        if not auth:
            auth["cookie"] = self.cookie
        status, _, result = self.request("POST", self.url + "/mr-line-marks", payload, **auth)
        self.assertEqual(status, expected, result)
        return result

    def test_strict_permissions_eligibility_duplicate_revoke_and_frozen_stats(self):
        original = copy.deepcopy(self.strict)
        initial = self.view()
        self.assertTrue(initial["can_manage_mr_line_marks"])
        self.assertFalse(self.view(self.outsider)["can_manage_mr_line_marks"])
        self.assertTrue(initial["projection"]["strict_match"])
        self.assertEqual(initial["projection"]["summary"]["partially_covered"], 1)
        lines = self.detail(initial)["lines"]
        self.assertTrue(lines[0]["can_mark_unreachable"])
        self.assertEqual([row.get("can_mark_unreachable") for row in lines[1:6]], [None]*5)
        for invalid in (2, 3, 4, 5, 6, 999):
            self.assertEqual(self.write(self.action(initial, line=invalid), 400)["error"], "line_not_markable")
        action = self.action(initial)
        self.write(action, 401, cookie=None)
        self.write(action, 403, token=self.operator)
        self.write(action, 403, cookie=self.cookie, origin=False)
        self.write(action, 404, cookie=self.outsider)
        mark = self.write(action)["annotation_id"]
        self.assertEqual(self.write(action)["annotation_id"], mark)
        self.write(self.action(initial, line=7), 409)
        latest = self.view(self.other_cookie)
        self.assertNotEqual(latest["presentation_id"], initial["presentation_id"])
        detail = self.detail(latest)
        self.assertEqual(detail["lines"][0]["state"], "uncovered")
        self.assertEqual(detail["lines"][0]["marked_unreachable"], mark)
        self.assertEqual(detail["file"]["marked_unreachable"], 1)
        self.assertEqual(self.detail(initial)["file"]["marked_unreachable"], 0)
        for field in ("measurable", "uncovered", "changed_line_coverage_percent"):
            self.assertEqual(latest["projection"]["summary"][field], initial["projection"]["summary"][field])
        self.assertEqual(latest["projection"]["summary"]["marked_unreachable"], 1)
        self.assertEqual(latest["projection"]["summary"]["partially_covered"], 1)
        extension = self.resolver.resolve_presentation(self.gitlab.merge_request.web_url, self.version)
        self.assertNotIn("marked_unreachable", extension["projection"]["summary"])
        self.assertNotIn("partially_covered", extension["projection"]["summary"])
        with self.assertRaises(CoverageReportError):
            self.resolver.resolve_presentation(self.gitlab.merge_request.web_url, self.version,
                                               latest["presentation_id"], self.file_id)
        revoke = self.action(latest, annotation=mark)
        self.assertFalse(self.write(revoke, cookie=self.other_cookie)["marked"])
        current = self.view()
        self.assertEqual(current["projection"]["summary"]["marked_unreachable"], 0)
        new = self.write(self.action(current))["annotation_id"]
        self.assertNotEqual(new, mark)
        self.write(revoke, 409)
        self.write(self.action(self.view(), annotation=mark), 409)
        self.assertEqual(self.detail(self.view())["lines"][0]["marked_unreachable"], new)
        self.assertEqual(original, self.strict)

    def test_mapping_shift_rename_scope_exit_and_worker_invalidation_survive_restart(self):
        self.evidence = [self.miss]
        initial = self.view()
        mark = self.write(self.action(initial))["annotation_id"]
        source = "inserted()\n" + self.git.original
        shifted = self.git.commit({self.path: source})
        self.show("121", shifted)
        view = self.view()
        self.assertEqual(self.detail(view)["lines"][1]["marked_unreachable"], mark)
        self.assertIsNone(self.detail(view)["lines"][0].get("can_mark_unreachable"))
        self.write(self.action(initial), 409)
        renamed = "Renamed.swift"
        (self.git.root / self.path).rename(self.git.root / renamed)
        head_a = self.git.commit({renamed: source})
        self.show("122", head_a)
        self.assertEqual(self.detail(self.view(), renamed)["lines"][1]["marked_unreachable"], mark)
        self.show("123", head_a, base=head_a)
        self.assertEqual(self.view()["projection"]["summary"]["marked_unreachable"], 0)
        self.show("124", head_a)
        self.assertEqual(self.detail(self.view(), renamed)["lines"][1]["marked_unreachable"], mark)
        head_b = self.git.commit({renamed: source.replace("execute_01()", "altered_01()")})
        self.show("125", head_b)
        sync = RepositorySyncService(self.resolver.coverage_store, self.gitlab, self.logger,
                                     mark_observer=self.resolver.mark_observer)
        with patch.object(sync._synchronizer, "synchronize", return_value=()) as synchronize:
            sync._synchronize_cycle(self.cycle_id, ())
            self.assertEqual(synchronize.call_args.args[0].head_sha, head_b)
        with sqlite3.connect(self.runtime.database) as database:
            self.assertEqual(database.execute("SELECT status FROM mr_line_marks WHERE id=?", (mark,)).fetchone(),
                             ("invalidated",))
        self.stop_server()
        self.start_server()
        self.show("126", head_a)
        restored = self.view()
        self.assertEqual(restored["projection"]["summary"]["marked_unreachable"], 0)
        line = self.detail(restored, renamed)["lines"][1]
        self.assertTrue(line["can_mark_unreachable"])
        self.assertNotEqual(self.write(self.action(restored, path=renamed, line=2))["annotation_id"], mark)

    def test_unavailable_observed_transition_is_retried_before_restored_head(self):
        mark = self.write(self.action(self.view()))["annotation_id"]
        edited = self.git.commit({self.path: self.git.original.replace("execute_01()", "changed_01()")})
        self.show("121", edited)
        with patch("ioscoverage.analysis.mapping.mr_mark_identity.fixed_diff",
                   side_effect=GitRepositoryError("git_object_not_found", "unavailable")):
            self.assertEqual(self.view()["projection"]["summary"]["marked_unreachable"], 0)
            self.stop_server()
            self.start_server()
            self.show("122", self.git.a)
            pending = self.view()
            self.assertEqual(pending["projection"]["summary"]["marked_unreachable"], 0)
        self.resolver.mark_observer.reconcile(self.cycle_id, "ExampleApp")
        recovered = self.view()
        self.assertNotEqual(pending["presentation_id"], recovered["presentation_id"])
        self.assertTrue(self.detail(recovered)["lines"][0]["can_mark_unreachable"])
        with sqlite3.connect(self.runtime.database) as database:
            self.assertEqual(database.execute("SELECT status FROM mr_line_marks WHERE id=?", (mark,)).fetchone(),
                             ("invalidated",))

    def test_mapped_partial_and_complete_hits_remove_the_badge(self):
        self.evidence = [self.miss]
        initial = self.view()
        self.assertFalse(initial["projection"]["strict_match"])
        self.assertEqual(initial["projection"]["summary"]["partially_covered"], 1)
        self.write(self.action(initial))
        self.assertEqual(self.view()["projection"]["summary"]["marked_unreachable"], 1)
        self.evidence.append(self.make_export(hit=1, partial=True))
        partial = self.view()
        line = self.detail(partial)["lines"][0]
        self.assertEqual(line["state"], "uncovered")
        self.assertNotIn("can_mark_unreachable", line)
        self.assertEqual(partial["projection"]["summary"]["marked_unreachable"], 0)
        self.assertEqual(partial["projection"]["summary"]["partially_covered"], 1)
        # The new export partially hits row 1 and fully covers the previously partial row 2.
        self.assertEqual(self.detail(partial)["lines"][1]["state"], "covered")
        self.write(self.action(partial), 400)
        self.evidence.append(self.make_export(hit=1))
        complete = self.view()
        self.assertEqual(self.detail(complete)["lines"][0]["state"], "covered")
        self.assertEqual(complete["projection"]["summary"]["marked_unreachable"], 0)
        self.assertEqual(complete["projection"]["summary"]["partially_covered"], 0)

    def test_new_mark_and_revoke_win_when_pending_old_identity_catches_up(self):
        original = self.write(self.action(self.view()))["annotation_id"]
        head = self.git.commit({self.path: self.git.original + "another_call()\n"})
        self.show("121", head)
        with patch("ioscoverage.analysis.mapping.mr_mark_identity.fixed_diff",
                   side_effect=GitRepositoryError("git_object_not_found", "unavailable")):
            view = self.view()
            self.assertTrue(self.detail(view)["lines"][0]["can_mark_unreachable"])
            new = self.write(self.action(view))["annotation_id"]
            self.write(self.action(self.view(), annotation=new))
        self.resolver.mark_observer.reconcile(self.cycle_id, "ExampleApp")
        self.assertEqual(self.view()["projection"]["summary"]["marked_unreachable"], 0)
        with sqlite3.connect(self.runtime.database) as database:
            self.assertEqual(database.execute("SELECT status FROM mr_line_marks WHERE id=?", (original,)).fetchone(),
                             ("superseded",))

    def test_v5_runtime_upgrades_additively_on_server_restart(self):
        self.stop_server()
        with sqlite3.connect(self.runtime.database) as database:
            before = database.execute("SELECT * FROM coverage_cycles").fetchall()
            database.executescript("""
                DROP TABLE mr_line_marks;
                DROP TABLE mr_mark_observations;
                DROP TABLE mr_mark_state;
                PRAGMA user_version = 5;
            """)
        self.start_server()
        with sqlite3.connect(self.runtime.database) as database:
            self.assertEqual(database.execute("PRAGMA user_version").fetchone(), (6,))
            self.assertEqual(database.execute("SELECT * FROM coverage_cycles").fetchall(), before)
        self.assertTrue(self.view()["can_manage_mr_line_marks"])
        self.assertTrue(self.write(self.action(self.view()))["marked"])


    def test_overlapping_verified_edit_is_persisted_before_restored_version(self):
        mark = self.write(self.action(self.view()))["annotation_id"]
        edited = self.git.commit({self.path: self.git.original.replace("execute_01()", "changed_01()")})
        observer = self.resolver.mark_observer
        before_intake = threading.Event()
        continue_intake = threading.Event()
        next_request = threading.Event()
        restored_intake = threading.Event()
        observe = observer.observe
        resolve = self.resolver.resolve_cycle_presentation

        def pause_edit(cycle_id, version, diff):
            if version == "121":
                before_intake.set()
                self.assertTrue(continue_intake.wait(5))
            elif version == "122":
                restored_intake.set()
            return observe(cycle_id, version, diff)

        def record_request(*args, **kwargs):
            if self.version == "122":
                next_request.set()
            return resolve(*args, **kwargs)

        self.show("121", edited)
        with patch.object(observer, "observe", side_effect=pause_edit), patch.object(
                self.resolver, "resolve_cycle_presentation", side_effect=record_request), ThreadPoolExecutor(2) as pool:
            edit = pool.submit(self.view)
            try:
                self.assertTrue(before_intake.wait(5))
                self.show("122", self.git.a)
                restore = pool.submit(self.view)
                self.assertTrue(next_request.wait(5))
                self.assertFalse(restored_intake.wait(0.25))
            finally:
                continue_intake.set()
            self.assertEqual(edit.result()["page_version"], "121")
            self.assertEqual(restore.result()["projection"]["summary"]["marked_unreachable"], 0)
        self.stop_server()
        self.start_server()
        self.assertEqual(self.view()["projection"]["summary"]["marked_unreachable"], 0)
        with sqlite3.connect(self.runtime.database) as database:
            self.assertEqual(database.execute("SELECT status FROM mr_line_marks WHERE id=?", (mark,)).fetchone(),
                             ("invalidated",))

    def test_write_rejects_new_independent_evidence_at_same_formal_generation(self):
        self.evidence = [self.miss]
        view = self.view()
        waiting = threading.Event()
        resume = threading.Event()
        fetch = self.gitlab.fetch_latest_version
        post_lookups = 0

        def pause_final_lookup(url):
            nonlocal post_lookups
            version = fetch(url)
            if not waiting.is_set():
                post_lookups += 1
                if post_lookups == 2:
                    waiting.set()
                    self.assertTrue(resume.wait(5))
            return version

        with patch.object(self.gitlab, "fetch_latest_version", side_effect=pause_final_lookup), ThreadPoolExecutor(1) as pool:
            post = pool.submit(self.request, "POST", self.url + "/mr-line-marks",
                               self.action(view), cookie=self.cookie)
            try:
                self.assertTrue(waiting.wait(5))
                self.evidence.append(self.make_export(hit=1, partial=True))
                latest = self.view()
                self.assertEqual(latest["report"]["generation"], view["report"]["generation"])
                self.assertNotEqual(latest["presentation_id"], view["presentation_id"])
                self.assertNotIn("can_mark_unreachable", self.detail(latest)["lines"][0])
            finally:
                resume.set()
            status, _, body = post.result()
        self.assertEqual((status, body["error"]), (409, "presentation_expired"))
        with sqlite3.connect(self.runtime.database) as database:
            self.assertEqual(database.execute("SELECT COUNT(*) FROM mr_line_marks").fetchone(), (0,))

    def test_mark_revisions_keep_the_base_warm_and_extension_has_no_mark_source_scan(self):
        load = self.report_store.get_mr_report_snapshot
        with patch.object(self.report_store, "get_mr_report_snapshot", wraps=load) as load_base, patch(
                "ioscoverage.server.mr_coverage_resolver.exclude_snapshot_non_executable",
                wraps=exclude_snapshot_non_executable) as classify:
            view = self.view()
            for _ in range(5):
                mark = self.write(self.action(view))["annotation_id"]
                view = self.view()
                self.write(self.action(view, annotation=mark))
                view = self.view()
            self.assertEqual(load_base.call_count, 1)
            self.resolver.resolve_presentation(self.gitlab.merge_request.web_url, self.version)
            self.assertEqual(load_base.call_count, 2)
            self.assertEqual([call.kwargs["mark_evidence"] for call in classify.call_args_list], [True, False])

    def test_worker_bounds_historical_fetches_and_priority_repair_skips_mark_intake(self):
        self.write(self.action(self.view()))
        observer = self.resolver.mark_observer
        for number in range(121, 132):
            observer.store.observe(self.cycle_id, str(number), f"{number:040x}")
        self.show("132", self.git.a)
        sync = RepositorySyncService(self.resolver.coverage_store, self.gitlab, self.logger,
                                     mark_observer=observer)
        with patch.object(sync._synchronizer, "synchronize", return_value=("repository_sync_failed",)) as fetch:
            with self.assertLogs(self.logger, level="WARNING") as output:
                for number in range(133, 140):
                    sync._synchronize_cycle(self.cycle_id, ())
                    observer.store.observe(self.cycle_id, str(number), f"{number:040x}")
            batches = [tuple(int(sha, 16) for sha in call.kwargs["observed_shas"])
                       for call in fetch.call_args_list]
            self.assertTrue(all(len(batch) <= RECOVERY_BATCH_SIZE for batch in batches))
            self.assertEqual(batches[:6], [(121, 122), (123, 124), (125, 126),
                                          (127, 128), (129, 130), (131,)])
            self.assertEqual(batches[6], (121, 122))
            self.assertIn("mr_mark_recovery_pending", output.output[0])
            self.assertIn("line_proof_unavailable", output.output[0])
        with patch.object(self.gitlab, "fetch_latest_version", side_effect=AssertionError), patch.object(
                sync._synchronizer, "synchronize", return_value=()) as fetch:
            sync._synchronize_cycle(self.cycle_id, (self.git.a,))
            self.assertEqual(fetch.call_args.args[1], (self.git.a,))
            self.assertFalse(fetch.call_args.kwargs)
