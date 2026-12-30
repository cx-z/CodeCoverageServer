"""Read-only GitLab MR, Cycle, Build, and report identity resolver."""

import re
import hashlib
import json
import threading
import time
import copy
import logging
import sqlite3
from contextlib import ExitStack
from ioscoverage.memory.events import span
from concurrent.futures import Future
from contextlib import nullcontext
from collections import OrderedDict
from datetime import datetime

from ioscoverage.analysis.mr_presentation import MergeRequestPresentation, LOCAL_ERRORS
from typing import Dict, Mapping, Optional

from ioscoverage.integrations.gitlab_mr import (
    GitLabMRClient,
    GitLabMRClientError,
    GitLabMergeRequest,
    NormalizedMRURL,
    normalize_mr_url,
)
from ioscoverage.server.mr_mark_presentation import apply_mark_action, attach_marks
from ioscoverage.server.analysis_display import analysis_display_status
from ioscoverage.storage.analysis_state import AnalysisStateStore, AnalysisStateStoreError
from ioscoverage.storage.coverage_store import CoverageStore, CoverageStoreError
from ioscoverage.storage.mr_line_state import MRLineState
from ioscoverage.storage.reports import CoverageReportError, CoverageReportStore


GIT_SHA_PATTERN = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
PRODUCT_GITLAB_STATUSES = {"mr_not_open", "mr_diff_refs_not_ready"}
PENDING_ANALYSIS_STATUSES = {"queued", "running"}
SUMMARY_FIELDS = (
    "changed_new_side",
    "measurable",
    "covered",
    "uncovered",
    "not_measurable",
    "unknown",
    "changed_line_coverage_percent",
)


def extension_transport(document):
    """Keep legacy exact-key JSON references; add optional presentation labels in headers."""
    report = document.get('report')
    if not isinstance(report,dict) or report.get('coverage_engine') != 'jacoco':
        return document,{}
    headers = {'X-Coverage-Engine':'jacoco','Access-Control-Expose-Headers':'X-Coverage-Engine, X-Coverage-Variant'}
    variant = report.get('variant')
    if isinstance(variant,str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,127}',variant):
        headers['X-Coverage-Variant'] = variant
    fields = ('generation','updated_at','current_build_id','summary','build_diff','summary_api')
    return {**document,'report':{key:report[key] for key in fields}},headers


class MergeRequestCoverageResolver:
    """Combines report identities and coordinates Cycle-only annotation requests."""

    def __init__(
        self,
        gitlab_client: GitLabMRClient,
        coverage_store: CoverageStore,
        analysis_state_store: AnalysisStateStore,
        report_store: CoverageReportStore,
        mark_observer=None,
    ):
        """Captures startup-fixed collaborators and accepts no request-controlled paths."""

        self.gitlab_client = gitlab_client
        self.coverage_store = coverage_store
        self.analysis_state_store = analysis_state_store
        self.report_store = report_store
        self.mark_observer = mark_observer
        # Cache owns immutable derived snapshots, not mutable Build/Run or Git state.
        self._presentations = OrderedDict()
        self._mark_presentations = OrderedDict()
        self._presentation_inputs = {}
        self._projection_pending = {}
        self._presentation_lock = threading.Lock()
        self._projection_slots = threading.BoundedSemaphore(2)

    def resolve(self, mr_url: object, *, for_presentation=False) -> Dict[str, object]:
        """Resolve schema 1 fully, or discover local identity for a schema-2 cold owner.

        Presentation callers must pass the discovered reference through the
        existing snapshot cache before issuing an annotatable presentation.
        """

        status, mr_document, cycle = self._lookup_mr(mr_url)
        return self._resolve_report(status, mr_document, cycle, for_presentation=for_presentation)

    def _lookup_mr(self, mr_url, *, include_state=False):
        """Resolves trusted live MR refs and the matching Cycle before report discovery."""

        normalized = normalize_mr_url(mr_url, self.gitlab_client.project_registry)
        try:
            merge_request = self.gitlab_client.fetch(mr_url, allow_closed=True)
        except GitLabMRClientError as error:
            if error.code not in PRODUCT_GITLAB_STATUSES:
                raise
            result=(error.code, self._normalized_mr_document(normalized), None)
            return (*result,None) if include_state else result
        document = self._mr_document(merge_request)
        cycle = self.coverage_store.find_cycle_by_merge_request(merge_request.project, merge_request.iid)
        result=(("cycle_not_found" if cycle is None else None), document, cycle)
        return (*result,merge_request.state) if include_state else result

    def _resolve_report(self, status, mr_document, cycle, *, for_presentation, cycle_web=False):
        """Combines the lookup result with the latest successful formal report."""

        if cycle is None:
            return self._document(status, False, False, mr_document, None, None, None)

        cycle_id = str(cycle["id"])
        if hasattr(self.coverage_store,'get_round') and self.coverage_store.get_round(cycle_id)['lifecycle']=='archived':
            raise CoverageReportError('report_retired','The formal report retired; use MR presentation schema 2')
        try:
            state = self.analysis_state_store.get_state(cycle_id)
        except AnalysisStateStoreError as error:
            raise CoverageReportError("report_identity_mismatch", "Analysis state is invalid") from error
        analysis = self._analysis_document(state)
        if cycle_web:
            analysis["display_status"] = analysis_display_status(state, self.coverage_store)
        if state.get("latest_success_generation") is None:
            if state.get("status") in PENDING_ANALYSIS_STATUSES:
                status, should_poll = "analysis_pending", True
            elif state.get("status") == "failed":
                status, should_poll = "analysis_failed", False
            else:
                status, should_poll = "report_not_available", False
            return self._document(
                status,
                False,
                should_poll,
                mr_document,
                {"id": cycle_id},
                analysis,
                None,
            )

        report = (self._mr_report_reference(cycle_id) if for_presentation
                  else self.report_store.get_report(cycle_id))
        self._validate_report_state_identity(cycle_id, state, report)
        try:
            build = self.coverage_store.get_build(str(report["current_build_id"]))
        except CoverageStoreError as error:
            raise CoverageReportError("report_identity_mismatch", "Report Build is invalid") from error
        build_diff = self._validated_build_diff(cycle_id, build)
        report_document = self._report_document(cycle_id, report, build_diff)
        if build_diff != mr_document["diff"]:
            return self._document(
                "stale_diff",
                False,
                state.get("status") in PENDING_ANALYSIS_STATUSES,
                mr_document,
                {"id": cycle_id},
                analysis,
                report_document,
            )
        if state.get("status") in PENDING_ANALYSIS_STATUSES:
            status, should_poll = "analysis_pending", True
        elif state.get("status") == "failed":
            status, should_poll = "analysis_failed", False
        else:
            status, should_poll = "ready", False
        return self._document(
            status,
            True,
            should_poll,
            mr_document,
            {"id": cycle_id},
            analysis,
            report_document,
        )

    def resolve_cycle_presentation(self, cycle_id, page_version=None, presentation_id=None, file_id=None, round_number=None):
        """Issues a Cycle snapshot after recording any verified current MR version."""

        cycle = self.coverage_store.get_cycle(cycle_id)
        reader=self._archive_reader()
        if reader is not None:
            if file_id is not None and any(r['archive_id']==presentation_id for r in self.coverage_store.list_rounds(cycle_id)):
                return reader.detail(cycle_id,page_version,presentation_id,file_id)
            owner=self.coverage_store.get_round(cycle_id,round_number)
            if owner['lifecycle']=='archived':
                if file_id is not None:
                    raise CoverageReportError('presentation_expired','Refresh the final archive file identity')
                return reader.view(owner)
            if round_number is not None and round_number != cycle['round_number']:
                raise CoverageReportError('round_not_archived','This previous round is still blocked; its archive is not yet available')
        mr_url = cycle.get("mr_url")
        if not mr_url:
            if file_id is not None:
                raise CoverageReportError("presentation_expired", "MR presentation must be refreshed")
            report = self.report_store.get_report(cycle_id)
            return {"schema_version": 2, "status": "build_report", "can_annotate": True,
                    "cycle": {"id": cycle_id}, "analysis": None, "mr": None,
                    "report": report, "page_version": None, "presentation_id": None,
                    "projection": {"strict_match": True, "summary": report["summary"], "files": report["files"]}}
        if file_id is not None:
            detail = self._resolve_presentation(mr_url, page_version, presentation_id, file_id, cycle_web=True)
            if detail["cycle_id"] != cycle_id:
                raise CoverageReportError("presentation_expired", "MR presentation must be refreshed")
            return detail
        observer = self.mark_observer
        newer = False
        with observer.ordered_intake(cycle_id) if observer is not None else nullcontext():
            status, mr, matched = self._lookup_mr(mr_url)
            if matched is not None and str(matched["id"]) != cycle_id:
                raise CoverageReportError("report_identity_mismatch", "MR belongs to another Cycle")
            version = self.gitlab_client.fetch_latest_version(mr_url) if matched is not None else None
            verified = version is not None and version["diff"] == mr["diff"]
            if observer is not None and verified:
                newer = observer.observe(cycle_id, version["id"], version["diff"])
        if observer is not None and verified:
            observer.refresh(cycle_id, cycle["project"], newer)
        result = self._resolve_report(status, mr, matched, for_presentation=True, cycle_web=True)
        if version is None:
            return {**result, "schema_version": 2, "page_version": None,
                    "presentation_id": None, "projection": None}
        if result["report"] is None:
            result = self._project_cycle_diff(mr_url, cycle, result, version)
        else:
            result = self._project_presentation(mr_url, version["id"], result, version["diff"], cycle_web=True)
        if hasattr(self.coverage_store,'archive_history'):
            result.update(round_number=cycle['round_number'],lifecycle=cycle['lifecycle'],archives=cycle['archives'])
        return result

    def _attach_cycle_marks(self, result, scope, base_id, base, base_input, discovery_id=None):
        """Binds a Cycle-only overlay to the shared evidence and durable revision."""

        cycle_id = result["cycle"]["id"]
        store = self.mark_observer.store
        with self.mark_observer.ordered_intake(cycle_id):
            marks = store.snapshot(cycle_id, include_history=False)
        version = store.version_key(result["page_version"])
        head = result["mr"]["diff"]["head_sha"]
        revision = marks[0]["revision"]
        key = hashlib.sha256(
            f"cycle-line-marks/3:{base_id}:{revision}:{discovery_id}".encode()).hexdigest()

        def create_overlay():
            overlay = attach_marks(base, marks, version, head)
            return {**overlay, "mark_identity": {"version": version, "revision": revision, "evidence": base_id,
                                                  "evidence_input": base_input,
                                                  "classification": base.get('_classification_reference'),
                                                  "discovery": discovery_id,
                                                  "line_state_references": base.get("_line_state_references")}}

        return self._cached_presentation(key, (*scope, "cycle_web"), create_overlay, derived=True)

    def _cycle_presentation_snapshot(self, cycle_id, page_version, presentation_id):
        """Pins a Cycle-owned immutable snapshot under its issued page identity."""
        reader=self._archive_reader()
        if reader is not None and any(r['archive_id']==presentation_id for r in self.coverage_store.list_rounds(cycle_id)):
            return reader.snapshot(cycle_id,page_version,presentation_id)[1]
        derived = self.mark_observer is not None
        scope, snapshot = self._presentation_snapshot(presentation_id, derived=derived)
        if snapshot["cycle_id"] != cycle_id or scope[2] != page_version:
            raise CoverageReportError("presentation_expired", "MR presentation must be refreshed")
        return snapshot

    @staticmethod
    def _cycle_file_descriptor(detail, partial=None):
        """Uses one subset-count definition for file lists and paged detail descriptors."""
        if partial is None:
            partial = sum(bool(row.get("partially_covered")) for row in detail["lines"])
        return {**detail["file"], "partially_covered": partial}

    def cycle_presentation_files(self, cycle_id, page_version, presentation_id):
        """Projects file counts without copying source rows or nested evidence."""
        snapshot = self._cycle_presentation_snapshot(cycle_id, page_version, presentation_id)
        return [self._cycle_file_descriptor(snapshot["details"][file["file_id"]])
                for file in snapshot["files"]]

    def cycle_presentation_file_page(self, cycle_id, page_version, presentation_id, file_id,
                                     offset, limit, matches, project, max_bytes=100000):
        """Projects a bounded row page while leaving all unselected evidence in the snapshot.

        The request-confined callbacks only read row facts and return new values. No
        cache lock is held during projection. Counting/filtering scans row metadata;
        only the selected page (and at most one byte-budget candidate) is projected.
        Web/extension full-detail operations retain their original contract.
        """
        snapshot = self._cycle_presentation_snapshot(cycle_id, page_version, presentation_id)
        if file_id not in snapshot["details"]:
            raise CoverageReportError("presentation_expired", "MR presentation must be refreshed")
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
            raise CoverageStoreError("invalid_fields", "Page coordinates are invalid")
        detail = snapshot["details"][file_id]
        selected = []
        total = partial = size = 0
        page_full = False
        for row in detail["lines"]:
            partial += bool(row.get("partially_covered"))
            if not matches(row):
                continue
            position = total
            total += 1
            if position < offset or page_full:
                continue
            projected = project(row)
            length = len(json.dumps(projected, ensure_ascii=False, allow_nan=False).encode('utf-8'))
            if length > max_bytes:
                raise CoverageStoreError("response_too_large", "Row exceeds page budget")
            if size + length > max_bytes:
                page_full = True
                continue
            selected.append(projected)
            size += length
            page_full = len(selected) >= limit
        if offset > total:
            raise CoverageStoreError("invalid_fields", "Page offset is invalid")
        end = offset + len(selected)
        return {"file": self._cycle_file_descriptor(detail, partial), "lines": selected,
                "total": total, "next_offset": end if end < total else None}

    def write_cycle_mark(self, cycle_id, actor, payload):
        """Resolves current evidence and checks the live MR again before the short write."""

        owner=self.coverage_store.get_round(cycle_id) if hasattr(self.coverage_store,'get_round') else None
        if owner is not None and owner['lifecycle']!='active':
            raise CoverageReportError('cycle_round_ended','This testing round is read-only')
        view = self.resolve_cycle_presentation(cycle_id)
        if self.mark_observer is None or not view["presentation_id"]:
            raise CoverageReportError("presentation_expired", "The MR view has changed. Refresh and try again")
        _, snapshot = self._presentation_snapshot(view["presentation_id"], derived=True)
        cycle = self.coverage_store.get_cycle(cycle_id)
        version = self.gitlab_client.fetch_latest_version(cycle["mr_url"])
        if version != {"id": view["page_version"], "diff": view["mr"]["diff"]}:
            raise CoverageReportError("presentation_expired", "The MR view has changed. Refresh and try again")

        def check_evidence():
            """Compares atomic publication references and the retained evidence snapshot."""

            expected = snapshot["mark_identity"]
            discovery = self._mark_discovery_id(
                self.report_store.discover_mr_evidence_references(cycle_id, view["report"]))
            try:
                line_state = self._line_state(cycle["project"], cycle_id, view["report"])
            except (OSError, ValueError) as error:
                raise CoverageReportError("presentation_expired", "The MR view has changed. Refresh and try again") from error
            references = list(line_state.references) if line_state is not None else None
            with self._presentation_lock:
                latest = self._presentation_inputs.get(expected["evidence_input"])
            if (discovery != expected["discovery"] or references != expected["line_state_references"]
                    or latest is None or latest[0] != expected["evidence"]):
                raise CoverageReportError("presentation_expired", "The MR view has changed. Refresh and try again")
            definition = self.gitlab_client.project_registry.require(cycle['project'])
            if self._classification_reference(definition, cycle_id, view['mr']['diff'], view['report']) != expected.get('classification'):
                raise CoverageReportError('presentation_expired', 'The MR scope has changed. Refresh and try again')

        # Mark issuance reads the annotation revision under the same Cycle lock.
        # The final GitLab lookup stays outside it so a newer view can finish.
        with self.mark_observer.ordered_intake(cycle_id):
            return apply_mark_action(self.mark_observer.store, view, snapshot, actor, payload, check_evidence)

    def _presentation_snapshot(self, presentation_id, *, derived=False):
        """Pins an immutable cache value for a request without holding the cache lock."""

        with self._presentation_lock:
            cache = self._mark_presentations if derived else self._presentations
            cached = cache.get(presentation_id)
        if cached is None:
            raise CoverageReportError("presentation_expired", "MR presentation must be refreshed")
        return cached

    def _project_cycle_diff(self, mr_url, cycle, result, version):
        """Issues a Cycle-only source snapshot without fabricating a Build or coverage report."""

        result = {**result, "schema_version": 2, "page_version": version["id"],
                  "presentation_id": None, "projection": None}
        if version["diff"] != result["mr"]["diff"]:
            result.update(status="page_version_unverified", can_annotate=False)
            return result
        normalized = normalize_mr_url(mr_url, self.gitlab_client.project_registry)
        scope = (normalized.project.project, str(normalized.iid), version["id"])
        cycle_id = str(cycle["id"])
        generation = result["analysis"]["completed_generation"]
        classification = self._classification_reference(normalized.project, cycle_id, version['diff'])
        identity = {"version": "cycle-diff-only/7", "scope": scope, "cycle_id": cycle_id,
                    "classification": classification,
                    "diff": version["diff"], "generation": generation, "round": cycle.get("round_number",1)}
        key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()

        def create_snapshot():
            """Uses the existing fixed-Git projector with no Build evidence or published decisions."""

            definition = normalized.project
            repository = self.gitlab_client.project_registry.repository(definition.project)
            document = self._classification_document(definition, cycle_id, version['diff'], classification)
            try:
                snapshot = MergeRequestPresentation(repository, definition, self.coverage_store, classification=document).project(
                    cycle_id, version["diff"], [])
            except LOCAL_ERRORS as error:
                raise CoverageReportError("mr_data_unavailable", "Current MR Git data is unavailable") from error
            return {**snapshot, '_classification_reference': classification, "cycle_id": cycle_id, "round_number": cycle.get("round_number",1), "generation": generation, "strict_match": False}

        presentation_id, snapshot = self._cached_presentation(key, scope, create_snapshot)
        if self.mark_observer is not None:
            presentation_id, snapshot = self._attach_cycle_marks(result, scope, presentation_id, snapshot, key)
        result.update(status="diff_only", can_annotate=True, should_poll=True,
                      presentation_id=presentation_id, build_count=cycle.get("build_count"),
                      projection=copy.deepcopy({field: snapshot[field] for field in ("files", "summary", "strict_match")}),
                      notice=("No Build package yet" if cycle.get("build_count") == 0 else "No successful Build report yet")
                             + "; showing the MR diff only, without coverage data.")
        return result

    def resolve_presentation(self, mr_url, page_version, presentation_id=None, file_id=None):
        """Preserves the extension's schema-2 category-only mapped response contract."""

        return self._resolve_presentation(mr_url, page_version, presentation_id, file_id, extension=True)

    def _resolve_presentation(self, mr_url, page_version, presentation_id=None, file_id=None, *, extension=False, cycle_web=False):
        """Reads shared snapshots while keeping each consumer's summary representation local."""

        normalized = normalize_mr_url(mr_url, self.gitlab_client.project_registry)
        if not isinstance(page_version, str) or re.fullmatch(r"[1-9][0-9]{0,18}", page_version) is None:
            raise CoverageReportError("page_version_unverified", "Page diff version cannot be verified")
        scope = (normalized.project.project, str(normalized.iid), page_version)
        if file_id is not None:
            reader=self._archive_reader()
            if reader is not None:
                cycle=self.coverage_store.find_cycle_by_merge_request(normalized.project.project,normalized.iid)
                if cycle is not None and any(r['archive_id']==presentation_id for r in self.coverage_store.list_rounds(cycle['id'])):
                    _,mr,_,live_state=self._lookup_mr(mr_url,include_state=True)
                    document,snapshot=reader.snapshot(cycle['id'],page_version,presentation_id,extension=extension)
                    if extension:
                        self._require_archive_version(mr_url,live_state,document['observation']['page_version'],document['observation']['diff'])
                    if extension and (self.gitlab_client.fetch_version_refs(mr_url,page_version)!=mr['diff'] or mr['diff']!=document['observation']['diff']):
                        raise CoverageReportError('page_version_unverified','GitLab page does not match final MR archive')
                    detail=reader.detail_from_snapshot(document,snapshot,page_version,presentation_id,file_id,extension=extension)
                    if extension:
                        detail['file'].update(measurable=0,changed_line_coverage_percent=None)
                    return detail
            derived = cycle_web and self.mark_observer is not None
            issued_scope, snapshot = self._presentation_snapshot(presentation_id, derived=derived)
            if derived:
                scope = (*scope, "cycle_web")
            if issued_scope != scope or file_id not in snapshot["details"]:
                raise CoverageReportError("presentation_expired", "MR presentation must be refreshed")
            if extension and hasattr(self.coverage_store,'get_round'):
                current=self.coverage_store.get_round(snapshot['cycle_id'])
                if current['lifecycle']=='archived' or snapshot.get('round_number',1)!=current['round_number']:
                    raise CoverageReportError('presentation_expired','The current testing round must be refreshed')
            detail = {"schema_version": 2, "presentation_id": presentation_id, "page_version": page_version,
                      "cycle_id": snapshot["cycle_id"], "mr_iid": scope[1], "generation": snapshot["generation"],
                      **copy.deepcopy(snapshot["details"][file_id])}
            for line in detail["lines"]:
                line.pop("_mark_evidence", None)
            if extension and not snapshot["strict_match"]:
                detail["file"].update(measurable=0, changed_line_coverage_percent=None)
            return detail
        # Archive reads on GitLab still require live page/version/three-ref verification.
        reader=self._archive_reader()
        if reader is not None:
            _,mr,cycle,live_state=self._lookup_mr(mr_url,include_state=True)
            if cycle is not None:
                owner=self.coverage_store.get_round(cycle['id'])
                if owner['lifecycle']=='archived':
                    view=reader.view(owner,extension=True)
                    self._require_archive_version(mr_url,live_state,view['page_version'],view['mr']['diff'])
                    refs=self.gitlab_client.fetch_version_refs(mr_url,page_version)
                    if refs!=mr['diff'] or mr['diff']!=view['mr']['diff'] or page_version!=view['page_version']:
                        raise CoverageReportError('page_version_unverified','GitLab page does not match final MR archive')
                    if extension and view['projection'] is not None:
                        self._extension_categories(view['projection'])
                    return view
        result = self.resolve(mr_url, for_presentation=True)
        page_diff = (self.gitlab_client.fetch_version_refs(mr_url, page_version)
                     if result["report"] is not None else None)
        result = self._project_presentation(mr_url, page_version, result, page_diff)
        projection = result["projection"]
        if extension and projection is not None and not projection["strict_match"]:
            # These are request-owned copies; retain the Cycle ratio in the immutable cache.
            self._extension_categories(projection)
        return result

    def _require_archive_version(self,mr_url,state,page_version,diff):
        """Fail closed before the background observer catches reopening or a new ended version."""
        latest=self.gitlab_client.fetch_latest_version(mr_url)
        if state not in ('closed','merged') or latest['id']!=page_version or latest['diff']!=diff:
            raise CoverageReportError('presentation_expired','The ended MR changed; refresh the current testing round')

    @staticmethod
    def _extension_categories(projection):
        """Preserve the existing category-only contract on a request-owned mapped view."""
        for summary in (projection['summary'],*projection['files']):
            summary.update(measurable=0,changed_line_coverage_percent=None)

    @staticmethod
    def _same_line_states(left, right):
        """Require the same complete path/line classification, without collapsing duplicate rows."""
        def indexed(snapshot):
            rows = {}
            for detail in snapshot['details'].values():
                path = detail['file']['repo_relative_path']
                for line in detail['lines']:
                    key = path,line['new_line_number']
                    if key in rows:
                        return None
                    rows[key] = line['state']
            return rows

        states = indexed(left)
        return states is not None and states == indexed(right)

    def _project_presentation(self, mr_url, page_version, result, page_diff, *, cycle_web=False):
        """Shares version/ref verification, mapping and cache between both page entrypoints."""

        normalized = normalize_mr_url(mr_url, self.gitlab_client.project_registry)
        scope = (normalized.project.project, str(normalized.iid), page_version)
        result["schema_version"] = 2
        result["page_version"] = page_version
        result["presentation_id"] = None
        result["projection"] = None
        if result["report"] is None:
            return result
        if page_diff != result["mr"]["diff"]:
            result.update(status="page_version_unverified", can_annotate=False)
            return result
        cycle_id = result["cycle"]["id"]
        round_number=self.coverage_store.get_round(cycle_id)["round_number"] if hasattr(self.coverage_store,"get_round") else 1
        report = self._mr_report_reference(cycle_id)
        reference = result["report"]
        if any(report.get(field) != reference.get(field) for field in ("generation", "current_build_id", "updated_at")):
            raise CoverageReportError("report_identity_mismatch", "Report changed during MR resolution")
        cycle_marks = cycle_web and self.mark_observer is not None
        discovery = self.report_store.discover_mr_evidence_references(cycle_id, report) if cycle_marks else None
        if cycle_marks:
            independent = self.report_store.get_mr_evidence_references(cycle_id, report, discovered=discovery)
        else:
            independent = self.report_store.get_mr_evidence_references(cycle_id, report)
        android = report.get("coverage_engine") == "jacoco"
        discovery_failed = False
        try:
            line_state = self._line_state(scope[0], cycle_id, report)
        except (OSError, ValueError):
            line_state, discovery_failed = None, True
        # A failed directory read must never share the successfully empty input.
        initial_references = line_state.references if line_state is not None else None
        classification = self._classification_reference(normalized.project, cycle_id, page_diff, report)
        key = self._mr_projection_input(scope, cycle_id, page_diff, report, independent, initial_references, round_number, classification)

        def create_snapshot():
            """Computes a request-confined projection outside cache locks."""

            # Proof keys are confined to this Future owner and cold slot.
            validation = dict(validated_graphs=set()) if android else {}
            matching_refs = page_diff == reference["build_diff"]
            definition = normalized.project
            repository = self.gitlab_client.project_registry.repository(definition.project)
            document = self._classification_document(definition, cycle_id, page_diff, classification)
            presentation = MergeRequestPresentation(repository, definition, self.coverage_store, line_state, classification=document)
            residency = dict(android_coordinates=presentation.android_raw_coordinates(
                cycle_id, page_diff, dict.fromkeys(item['build_id'] for item in independent))) if android else {}
            with span("report_evidence_selection_load"):
                evidence = self.report_store.get_mr_evidence(cycle_id, report, independent, **validation, **residency)
            # Keep report-reader errors on their original fallback boundary.
            published = self.report_store.get_mr_report_snapshot(cycle_id, report, **validation)
            try:
                projection_options = {"exact_formal": True} if matching_refs and not android else {}
                with span("report_projection"):
                    snapshot = presentation.project(cycle_id, page_diff, evidence,
                        {"build_id": report["current_build_id"], **published}, **projection_options)
            except LOCAL_ERRORS as error:
                raise CoverageReportError("mr_data_unavailable", "Current MR Git data is unavailable") from error
            snapshot = {**snapshot, '_classification_reference': classification, "coverage_updated_at": self._coverage_updated_at(report, evidence)}
            if any(item.get('selection_retryable') for item in evidence):
                snapshot = {**snapshot, 'retryable': True, '_selection_retryable': True}
            if discovery_failed:
                logging.getLogger(__name__).warning("mr_line_state_discovery_failed")
                snapshot = {**snapshot, "retryable": True}
            strict = (matching_refs and (android or not independent)
                      and all(snapshot['summary'].get(field) == published['summary'].get(field)
                              for field in SUMMARY_FIELDS)
                      and self._same_line_states(snapshot, published))
            published_references = ()
            if line_state is not None:
                try:
                    published_references = line_state.publish(
                        database_path=getattr(self.coverage_store, "database_path", None))
                except (OSError, ValueError, sqlite3.Error):
                    logging.getLogger(__name__).warning("mr_line_state_publication_failed")
                    snapshot = {**snapshot, "retryable": True}
            snapshot = {**snapshot, "cycle_id": cycle_id, "round_number": round_number, "generation": report["generation"], "strict_match": strict}
            if line_state is not None:
                references = tuple(sorted(set(initial_references) | set(published_references)))
                snapshot["_line_state_references"] = list(references)
                if published_references:
                    # Only alias the exact revision this snapshot incorporated.
                    alias = self._mr_projection_input(scope, cycle_id, page_diff, report, independent, references, round_number, classification)
                    return snapshot, alias
            return snapshot

        presentation_id, snapshot = self._cached_presentation(key, scope, create_snapshot)
        if cycle_marks:
            presentation_id, snapshot = self._attach_cycle_marks(
                result, scope, presentation_id, snapshot, key, self._mark_discovery_id(discovery))
        # No identity is inferred from generation alone, including base/start-only changes.
        result["presentation_id"] = presentation_id
        result["projection"] = copy.deepcopy({field: snapshot[field] for field in ("files", "summary", "strict_match")})
        if cycle_web:
            result["projection"]["updated_at"] = snapshot.get("coverage_updated_at")
        result["can_annotate"] = True
        result["should_poll"] = True
        analysis_status = result["analysis"]["status"]
        result["status"] = "analysis_pending" if analysis_status in PENDING_ANALYSIS_STATUSES else (
            "analysis_failed" if analysis_status == "failed" else "ready")
        return result

    def _archive_reader(self):
        if not hasattr(self.coverage_store,'get_round') or getattr(self.report_store,'analysis_root',None) is None:
            return None
        from ioscoverage.server.mr_archive_reader import MRArchiveReader
        return MRArchiveReader(self.coverage_store,self._archive_document)

    def _archive_document(self,owner):
        """Validate once under the shared cold slots; retain immutable data in the bounded cache.

        Archive IDs bind all bytes. Reuse the existing derived-value cache/Future
        ownership without serializing or copying the full archive for each MCP page.
        """
        from ioscoverage.storage.mr_archive import MRArchiveStore
        key='mr-archive:'+owner['cycle_id']+':'+str(owner['round_number'])+':'+owner['archive_id']
        _,document=self._cached_presentation(key,('mr_archive',owner['cycle_id'],owner['round_number']),
            lambda:MRArchiveStore(self.report_store.analysis_root).load(owner),derived=True)
        return document

    def _line_state(self, project, cycle_id, report):
        """Opens compact state only for a verified report and registered Cycle."""
        analysis_root = getattr(self.report_store, "analysis_root", None)
        if analysis_root is not None and report is not None:
            engine = "jacoco" if report.get("coverage_engine") == "jacoco" else "llvm"
            return MRLineState(analysis_root, project, cycle_id, engine,
                self.coverage_store.get_round(cycle_id)["round_number"] if hasattr(self.coverage_store,"get_round") else 1)
        return None

    @staticmethod
    def _mr_projection_input(scope, cycle_id, diff, report, independent, retained, round_number=1, classification=None):
        """Binds the formal result, independent inputs and compact line-state revision."""
        identity = {"version": "mr-lines/30", "scope": scope, "cycle_id": cycle_id, "round_number": round_number, "diff": diff,
                    "classification": classification,
                    "generation": report["generation"], "build_id": report["current_build_id"],
                    "orchestration": report["orchestration_input_sha256"], "inputs": report["cycle_input_set_sha256"],
                    "independent_evidence": independent, "retained": retained}
        return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()

    def _classification_reference(self, definition, cycle_id, diff, report=None):
        """Read only fixed-head index metadata before entering the existing cold owner."""
        root = getattr(self.report_store, 'analysis_root', None)
        if getattr(definition, 'platform', None) != 'android' or root is None:
            return None
        from ioscoverage.storage.android_measurability import head_reference, rules_identity
        rules = getattr(definition, 'coverage_classification', ())
        variant = None
        if report is not None:
            build = self.coverage_store.get_build(report['current_build_id'])
            variant = build.get('manifest', {}).get('variant')
        try:
            reference = head_reference(root, cycle_id, project=definition.project, git_sha=diff['head_sha'], variant=variant, rules=rules)
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise CoverageReportError('android_source_scope_invalid', 'Android scope discovery is invalid') from error
        return dict(reference=reference, variant=variant, configuration_sha256=rules_identity(rules))

    def _classification_document(self, definition, cycle_id, diff, classification):
        """Cold validation fails explicitly for damaged declared evidence."""
        if classification is None or classification['reference'] is None:
            return None
        from ioscoverage.storage.android_measurability import head_context
        try:
            return head_context(self.report_store.analysis_root, cycle_id, classification['reference'],
                project=definition.project, git_sha=diff['head_sha'], variant=classification['variant'],
                rules=getattr(definition, 'coverage_classification', ()))
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise CoverageReportError('android_source_scope_invalid', 'Android scope completion is invalid') from error

    @staticmethod
    def _mark_discovery_id(references):
        """Fingerprints the references only, allowing a bounded commit-time check."""

        return hashlib.sha256(json.dumps(references, sort_keys=True).encode()).hexdigest()

    def _mr_report_reference(self, cycle_id):
        """Discover cache identity without external Android scans before cold ownership.

        Legacy report-store facades may provide only the fully validated reader.
        Production snapshots always revalidate through get_mr_report_snapshot.
        """

        reader = getattr(self.report_store, 'get_mr_report_reference', self.report_store.get_report)
        return reader(cycle_id)

    def _cached_presentation(self, input_key, scope, create_snapshot, *, derived=False):
        """Single-flights input computation; issued IDs permanently bind actual contents.

        Transiently degraded entries are retried after a bounded interval. An old
        issued ID still reads its original immutable details during recovery.
        """

        cache = self._mark_presentations if derived else self._presentations
        with self._presentation_lock:
            if derived and input_key in cache:
                if getattr(self, "memory_monitor", None):
                    self.memory_monitor.send("counter", label="report_hot_hit")
                return input_key, cache[input_key][1]
            current = self._presentation_inputs.get(input_key) if not derived else None
            if current is not None:
                issued_id, retry_at = current
                cached = cache.get(issued_id)
                if cached is not None and (retry_at is None or time.monotonic() < retry_at):
                    if getattr(self, "memory_monitor", None):
                        self.memory_monitor.send("counter", label="report_hot_hit")
                    return issued_id, cached[1]
            pending = self._projection_pending.get(input_key)
            owner = pending is None
            if owner:
                pending = Future()
                self._projection_pending[input_key] = pending
        if not owner:
            with span("report_future_wait", getattr(self, "memory_monitor", None)):
                if getattr(self, "memory_monitor", None):
                    self.memory_monitor.send("counter", label="report_future_wait")
                return pending.result()
        try:
            with span("report_cold_owner", getattr(self, "memory_monitor", None)):
                with ExitStack() as slots:
                    with span("report_slot_wait"):
                        slots.enter_context(self._projection_slots)
                    with span("report_evidence_load_and_projection"):
                        snapshot = create_snapshot()
                    alias = None
                    if isinstance(snapshot, tuple):
                        snapshot, alias = snapshot
                    if derived:
                        # The overlay key already binds a content-hashed base snapshot
                        # and the durable revision. Share untouched immutable rows.
                        issued_id = input_key
                    else:
                        with span("report_serialization"):
                            encoded = json.dumps(snapshot, sort_keys=True, separators=(",", ":"))
                            snapshot = json.loads(encoded)
                        issued_id = hashlib.sha256(((alias or input_key) + ":" + encoded).encode()).hexdigest()
            with span("report_cache_publish", getattr(self, "memory_monitor", None)):
                with self._presentation_lock:
                    cache.setdefault(issued_id, (scope, snapshot))
                    if not derived:
                        retry_at = time.monotonic() + 15 if snapshot.get("retryable") else None
                        self._presentation_inputs[input_key] = (issued_id, retry_at)
                        if alias is not None and alias not in self._projection_pending:
                            self._presentation_inputs.setdefault(alias, (issued_id, retry_at))
                    while len(cache) > 8:
                        removed_id, _ = cache.popitem(last=False)
                        if not derived:
                            self._presentation_inputs = {key: value for key, value in self._presentation_inputs.items()
                                                         if value[0] != removed_id}
                pending.set_result((issued_id, snapshot))
            return issued_id, snapshot
        except BaseException as error:
            pending.set_exception(error)
            raise
        finally:
            with self._presentation_lock:
                self._projection_pending.pop(input_key, None)

    def _validated_build_diff(
        self, cycle_id: str, build: Mapping[str, object]
    ) -> Dict[str, str]:
        """Returns the exact immutable Build comparison snapshot after identity checks."""

        if build.get("cycle_id") != cycle_id or build.get("artifact_state") != "ready":
            raise CoverageReportError("report_identity_mismatch", "Report Build identity changed")
        fields = {
            "base_sha": build.get("merge_base_sha"),
            "start_sha": build.get("target_sha_at_build"),
            "head_sha": build.get("git_sha"),
        }
        if any(
            not isinstance(value, str) or GIT_SHA_PATTERN.fullmatch(value) is None
            for value in fields.values()
        ):
            raise CoverageReportError("report_identity_mismatch", "Report Build diff is invalid")
        return {field: str(value) for field, value in fields.items()}

    def _validate_report_state_identity(
        self,
        cycle_id: str,
        state: Mapping[str, object],
        report: Mapping[str, object],
    ) -> None:
        """Rejects a report whose projected identity differs from persisted latest success."""

        expected = {
            "cycle_id": cycle_id,
            "generation": state.get("latest_success_generation"),
            "current_build_id": state.get("latest_success_current_build_id"),
            "orchestration_input_sha256": state.get(
                "latest_success_orchestration_sha256"
            ),
            "cycle_input_set_sha256": state.get("latest_success_cycle_input_sha256"),
        }
        if any(report.get(field) != value for field, value in expected.items()):
            raise CoverageReportError("report_identity_mismatch", "Report identity changed")

    @staticmethod
    def _coverage_updated_at(report, evidence):
        """Dates the verified evidence snapshot without using request or failed-attempt time."""

        values = [report.get("updated_at"), *(item.get("updated_at") for item in evidence
                  if item.get("payload") is not None and not item.get("error"))]
        dated = []
        for value in values:
            if not isinstance(value, str):
                continue
            try:
                instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
            except ValueError:
                continue
            if instant.tzinfo is not None:
                dated.append((instant, value))
        return max(dated, key=lambda item: item[0], default=(None, None))[1]

    def _analysis_document(self, state: Mapping[str, object]) -> Dict[str, object]:
        """Projects only the scheduler fields needed by a polling browser client."""

        return {
            "status": state.get("status"),
            "requested_generation": state.get("requested_generation"),
            "completed_generation": state.get("completed_generation"),
        }

    def _report_document(
        self,
        cycle_id: str,
        report: Mapping[str, object],
        build_diff: Dict[str, str],
    ) -> Dict[str, object]:
        """Projects one safe report reference without filesystem or artifact paths."""

        summary = report.get("summary")
        if not isinstance(summary, dict) or any(field not in summary for field in SUMMARY_FIELDS):
            raise CoverageReportError("report_format_unsupported", "Report summary is invalid")
        return {
            "generation": report.get("generation"),
            "updated_at": report.get("updated_at"),
            "current_build_id": report.get("current_build_id"),
            "summary": {field: summary[field] for field in SUMMARY_FIELDS},
            "build_diff": build_diff,
            "summary_api": "/api/v1/cycles/{}/report".format(cycle_id),
            **({key:report.get(key) for key in ('coverage_engine','platform','variant','line_policy','build_source_files')}
               if report.get('coverage_engine') == 'jacoco' else {}),
        }

    def _mr_document(self, merge_request: GitLabMergeRequest) -> Dict[str, object]:
        """Projects validated GitLab identity and all three current diff refs."""

        definition = self.gitlab_client.project_registry.require(merge_request.project)
        return {
            "host": definition.gitlab.host,
            "project_path": definition.gitlab.project_path,
            "iid": str(merge_request.iid),
            "canonical_url": merge_request.web_url,
            "diff": {
                "base_sha": merge_request.base_sha,
                "start_sha": merge_request.start_sha,
                "head_sha": merge_request.head_sha,
            },
        }

    def _normalized_mr_document(self, normalized: NormalizedMRURL) -> Dict[str, object]:
        """Returns safe URL identity when GitLab has no annotatable diff snapshot."""

        definition = normalized.project
        return {
            "host": definition.gitlab.host,
            "project_path": definition.gitlab.project_path,
            "iid": str(normalized.iid),
            "canonical_url": "https://{}/{}/merge_requests/{}".format(
                definition.gitlab.host, definition.gitlab.project_path, normalized.iid
            ),
            "diff": {"base_sha": None, "start_sha": None, "head_sha": None},
        }

    def _document(
        self,
        status: str,
        can_annotate: bool,
        should_poll: bool,
        mr: Dict[str, object],
        cycle: Optional[Dict[str, object]],
        analysis: Optional[Dict[str, object]],
        report: Optional[Dict[str, object]],
    ) -> Dict[str, object]:
        """Builds the fixed top-level resolver response schema."""

        return {
            "schema_version": 1,
            "status": status,
            "can_annotate": can_annotate,
            "should_poll": should_poll,
            "mr": mr,
            "cycle": cycle,
            "analysis": analysis,
            "report": report,
        }
