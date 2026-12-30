#!/usr/bin/env python3
"""Read-only, completion-verified projections for the local coverage report UI."""

import hashlib
import json
import re
import uuid
from pathlib import Path, PurePosixPath
from typing import Dict, List, Mapping, Tuple

from ioscoverage.storage.build_evidence import BuildEvidenceStore
from ioscoverage.storage.analysis_paths import result_path_matches
from ioscoverage.storage.cumulative_lines import decode_cumulative_lines
from ioscoverage.storage.retained_evidence import RetainedEvidenceError
from ioscoverage.storage.analysis_state import AnalysisStateStore, AnalysisStateStoreError


SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
MAX_REPORT_JSON_BYTES = 128 * 1024 * 1024
# Legacy cumulative lines repeat region evidence and can outgrow report metadata.
MAX_CUMULATIVE_LINE_JSON_BYTES = 512 * 1024 * 1024
# Shared schema-2 decisions need the same capacity as legacy inline evidence.
MAX_CUMULATIVE_EVIDENCE_JSON_BYTES = MAX_CUMULATIVE_LINE_JSON_BYTES


class CoverageReportError(Exception):
    """Carries one bounded report-read error safe for an HTTP response."""

    def __init__(self, code: str, message: str):
        """Creates a stable report error without exposing local paths."""

        super().__init__(message)
        self.code = code
        self.message = message


class CoverageReportStore:
    """Loads only the latest completion-protected report selected by persisted state."""

    def __init__(self, analysis_root: Path, state_store: AnalysisStateStore):
        """Owns fixed analysis roots; callers cannot override paths per request."""

        self.analysis_root = analysis_root.resolve()
        self.orchestration_root = self.analysis_root / "cycle-latest"
        self.cycle_coverage_root = self.analysis_root / "cycle-coverage"
        self.state_store = state_store

    def get_report(self, cycle_id: str) -> Dict[str, object]:
        """Returns summary and file identities for the latest successful generation."""

        return self._report_document(self._load_latest(cycle_id))

    def get_mr_report_reference(self, cycle_id: str) -> Dict[str, object]:
        """Discover local report identity; the MR cold owner validates external duties.

        This reference is not a validated formal report or deletion proof. A new
        presentation must call get_mr_report_snapshot inside its Future/slots;
        warm presentations may reuse only their already frozen contents.
        """

        return self._report_document(self._load_latest(cycle_id, defer_fixed_reference=True))

    def _report_document(self, report: Mapping[str, object]) -> Dict[str, object]:
        """Projects the same public fields from a locally verified result identity."""

        summary = report["summary"]
        lines = summary.get("lines")
        if not isinstance(lines, dict):
            raise CoverageReportError(
                "report_format_unsupported", "Cycle line summary is invalid"
            )
        return {
            "schema_version": 1,
            **({"coverage_engine": "jacoco", "platform": "android", "build_source_files":summary.get('build_source_files',[]),"variant":summary.get("variant"),"line_policy":"all_measurable_instructions"} if summary.get("coverage_engine") == "jacoco" else {}),
            "cycle_id": report["cycle_id"],
            "generation": report["generation"],
            "status": "complete",
            "updated_at": report["updated_at"],
            "current_build_id": report["current_build_id"],
            "orchestration_input_sha256": report["orchestration_input_sha256"],
            "cycle_input_set_sha256": report["cycle_input_set_sha256"],
            "summary": {
                "changed_new_side": lines["changed_new_side"],
                "measurable": lines["measurable"],
                "covered": lines["covered"],
                "uncovered": lines["uncovered"],
                "not_measurable": lines["not_measurable"],
                "unknown": lines["unknown"],
                "deleted_excluded": lines["deleted_excluded"],
                "covered_with_inherited_evidence": lines[
                    "covered_with_inherited_evidence"
                ],
                "changed_line_coverage_percent": summary[
                    "changed_line_coverage_percent"
                ],
            },
            "files": report["files"],
        }

    def get_mr_report_snapshot(self, cycle_id: str, expected: Mapping[str, object], *, validated_graphs=None):
        """Projects all strict-path lines in one validated immutable read for MR display."""

        loaded = self._load_latest(cycle_id, validated_graphs=validated_graphs)
        for field in ("generation", "current_build_id", "orchestration_input_sha256", "cycle_input_set_sha256"):
            if loaded.get(field) != expected.get(field):
                raise CoverageReportError("report_identity_mismatch", "Report changed during MR projection")
        details = {}
        for file in loaded["files"]:
            details[file["file_id"]] = {"file": file, "lines": []}
        for line in loaded["changed_lines"]:
            file_id = hashlib.sha256(line["repo_relative_path"].encode("utf-8")).hexdigest()
            details[file_id]["lines"].append(self._line_document(line))
        return {"files": loaded["files"], "summary": expected["summary"], "details": details,
                **loaded.get("android_evidence", {})}

    def discover_mr_evidence_references(self, cycle_id, report):
        """Reads independent publication identities without loading report or export bodies."""

        cycle_id = self._normalize_uuid(cycle_id)
        try:
            allowed=self._round_build_ids(cycle_id)
            if report.get("coverage_engine") == "jacoco":
                from ioscoverage.storage.android_evidence import references
                return references(self.analysis_root, cycle_id,**({'build_ids':allowed} if allowed is not None else {}))
            return BuildEvidenceStore(self.analysis_root).references(cycle_id,**({'build_ids':allowed} if allowed is not None else {}))
        except (OSError, ValueError) as error:
            raise CoverageReportError("report_result_invalid", "Independent evidence identity is unavailable") from error

    def _round_build_ids(self,cycle_id):
        """Filter discovery before reading any earlier round's directory or pointer."""
        if not getattr(self.state_store,'has_rounds',False):
            return None
        task=self.state_store._task_key(cycle_id)
        with self.state_store._database() as connection:
            owner=connection.execute('SELECT round_number FROM cycle_rounds WHERE task_id=?',(task,)).fetchone()
            if owner is None:
                return None
            return {r[0] for r in connection.execute('SELECT id FROM builds WHERE cycle_id=? AND round_number=?',(cycle_id,owner[0]))}

    def get_mr_evidence_references(self, cycle_id, report, *, discovered=None):
        """Selects discovery inputs; Android selection is deferred to cold evidence loading."""

        cycle_id = self._normalize_uuid(cycle_id)
        references = (CoverageReportStore.discover_mr_evidence_references(self, cycle_id, report)
                      if discovered is None else discovered)
        if report.get("coverage_engine") == "jacoco":
            return references
        store = BuildEvidenceStore(self.analysis_root)
        if not references:
            return []
        directory = self.orchestration_root / cycle_id / report["orchestration_input_sha256"]
        self._validate_result_directory(directory, "complete.json", "orchestration_input_sha256", report["orchestration_input_sha256"])
        formal = self._load_json(directory / "results.json").get("single_build_results", [])
        formal_by_build = {item["build_id"]: item for item in formal}
        selected = []
        for reference in references:
            incorporated = formal_by_build.get(reference["build_id"])
            try:
                if incorporated is not None:
                    if incorporated["input_set_sha256"] == reference.get("input_set_sha256"):
                        continue
                    single = self.analysis_root / "single-build" / incorporated["build_id"] / incorporated["input_set_sha256"]
                    self._validate_reference(incorporated, single, "completion.json")
                    completion = self._load_json(single / "completion.json")
                    if self._file_identity(single / "inputs.json") != (
                            completion["outputs"]["inputs.json"]["size"], completion["outputs"]["inputs.json"]["sha256"]):
                        raise ValueError("formal inputs changed")
                    inputs = self._load_json(single / "inputs.json")
                    older = store.inputs(reference)
                    current_runs = {item["run_id"]: item for item in inputs["runs"]}
                    if (inputs.get("cycle_id") == cycle_id and inputs.get("build_id") == reference["build_id"] and
                            inputs.get("input_set_sha256") == incorporated["input_set_sha256"] and
                            all(current_runs.get(item["run_id"]) == item for item in older["runs"])):
                        continue
            except (CoverageReportError, OSError, ValueError, KeyError, TypeError):
                pass  # Keep the independent reference; full validation happens at projection time.
            selected.append(reference)
        return selected

    def get_mr_evidence(self, cycle_id: str, report: Mapping[str, object], independent_references=(), *, validated_graphs=None, android_coordinates=None):
        """Selects and loads exports inside the resolver's shared cold computation.

        The orchestration is revalidated against the exact supplied report pointer.
        Returned payloads remain internal and never appear in a public response.
        Optional Android coordinates bound residency only after full loading;
        missing Build entries retain the complete default representation.
        """

        cycle_id = self._normalize_uuid(cycle_id)
        if report.get("coverage_engine") == "jacoco":
            from ioscoverage.storage.android_evidence import load
            from ioscoverage.storage.android_selection import selection
            selected = selection(self.analysis_root,cycle_id,independent_references,validated_graphs=validated_graphs)
            evidence = []
            for reference in selected['references']:
                try:
                    evidence.append(load(self,cycle_id,reference,validated_graphs=validated_graphs,
                        line_coordinates=(android_coordinates or {}).get(reference['build_id'])))
                except (CoverageReportError,OSError,ValueError,KeyError,TypeError):
                    evidence.append(dict(build_id=reference.get('build_id'),input_set_sha256=reference.get('input_set_sha256'),
                                         payload=None,error='evidence_unavailable'))
            if selected['retryable']:
                # A transient proof failure must retry even if fallback loading
                # subsequently succeeds and the projector sees usable evidence.
                evidence[0]['selection_retryable'] = True
            return evidence
        orchestration_sha = report.get("orchestration_input_sha256")
        if not self._is_sha256(orchestration_sha):
            raise CoverageReportError("report_identity_mismatch", "Report evidence identity is invalid")
        directory = self.orchestration_root / cycle_id / orchestration_sha
        self._validate_result_directory(directory, "complete.json", "orchestration_input_sha256", orchestration_sha)
        references = self._load_json(directory / "results.json").get("single_build_results")
        if not isinstance(references, list):
            raise CoverageReportError("report_result_invalid", "Report evidence references are invalid")
        evidence = []
        seen = set()
        for reference in references:
            if not isinstance(reference, dict):
                raise CoverageReportError("report_result_invalid", "Report evidence reference is invalid")
            build_id, input_sha = reference.get("build_id"), reference.get("input_set_sha256")
            if not self._is_uuid(build_id) or not self._is_sha256(input_sha) or build_id in seen:
                raise CoverageReportError("report_identity_mismatch", "Report Build evidence identity is invalid")
            seen.add(build_id)
            item = {"build_id": build_id, "input_set_sha256": input_sha, "payload": None}
            try:
                single = self.analysis_root / "single-build" / build_id / input_sha
                if not result_path_matches(self.analysis_root, reference.get("output_directory"), single):
                    raise CoverageReportError("report_path_invalid", "Build evidence path is invalid")
                self._validate_reference(reference, single, "completion.json")
                self._validate_result_directory(single, "completion.json", "input_set_sha256", input_sha)
                inputs = self._load_json(single / "inputs.json")
                summary = self._load_json(single / "summary.json")
                if (summary.get("build_id") != build_id or summary.get("cycle_id") != cycle_id or
                        inputs.get("build_id") != build_id or inputs.get("cycle_id") != cycle_id or
                        inputs.get("input_set_sha256") != input_sha):
                    raise CoverageReportError("report_identity_mismatch", "Build evidence ownership is invalid")
                item["payload"] = self._load_json(single / "llvm-cov-export.json")
                item["inputs"] = inputs
                item["updated_at"] = summary.get("completed_at")
                item["export_sha256"] = self._file_identity(single / "llvm-cov-export.json")[1]
            except CoverageReportError:
                item["error"] = "evidence_unavailable"
            evidence.append(item)
        store = BuildEvidenceStore(self.analysis_root)
        for reference in independent_references:
            item = {"build_id": reference["build_id"], "input_set_sha256": reference.get("input_set_sha256"), "payload": None}
            try:
                single, validated = store.load(reference)
                item["inputs"] = validated["inputs"]
                item["updated_at"] = validated["completion"].get("completed_at")
                item["payload"] = self._load_json(single / "llvm-cov-export.json")
                item["export_sha256"] = self._file_identity(single / "llvm-cov-export.json")[1]
            except (CoverageReportError, RetainedEvidenceError, OSError, ValueError, KeyError):
                item["error"] = "evidence_unavailable"
            evidence.append(item)
        return evidence

    def get_file(self, cycle_id: str, file_id: str) -> Dict[str, object]:
        """Returns changed lines for one server-issued file identity, never a path input."""

        if not isinstance(file_id, str) or not SHA256_PATTERN.fullmatch(file_id):
            raise CoverageReportError("report_file_not_found", "report file was not found")
        report = self._load_latest(cycle_id, source_file_id=file_id)
        selected = next(
            (item for item in report["files"] if item["file_id"] == file_id), None
        )
        if selected is None:
            if report['summary'].get('coverage_engine') == 'jacoco':
                selected = next((item for item in report['summary'].get('build_source_files',[]) if item.get('file_id') == file_id),None)
                if selected is not None:
                    directory = self.cycle_coverage_root / cycle_id / report['current_build_id'] / report['cycle_input_set_sha256']
                    document = report.get('build_source_detail')
                    if document is None:
                        document = self._load_json(directory / 'build-source-files' / (file_id+'.json'))
                    if document.get('file') != selected or not isinstance(document.get('lines'),list):
                        raise CoverageReportError('report_identity_mismatch','Build source identity differs')
                    return dict(schema_version=1,cycle_id=cycle_id,generation=report['generation'],coverage_engine='jacoco',
                        current_build_id=report['current_build_id'],file=selected,lines=[self._line_document(line) for line in document['lines']])
            raise CoverageReportError("report_file_not_found", "report file was not found")
        path = selected["repo_relative_path"]
        changed_lines = [
            self._line_document(item)
            for item in report["changed_lines"]
            if item["repo_relative_path"] == path
        ]
        return {
            "schema_version": 1,
            "cycle_id": report["cycle_id"],
            "generation": report["generation"],
            "updated_at": report["updated_at"],
            "current_build_id": report["current_build_id"],
            "orchestration_input_sha256": report["orchestration_input_sha256"],
            "cycle_input_set_sha256": report["cycle_input_set_sha256"],
            "file": selected,
            "lines": changed_lines,
        }

    def _load_latest(self, cycle_id: str, *, defer_fixed_reference=False, validated_graphs=None, source_file_id=None) -> Dict[str, object]:
        """Loads latest success, retrying once if its identity advances during the read."""

        cycle_id = self._normalize_uuid(cycle_id)
        if getattr(self.state_store,'has_rounds',False):
            task=self.state_store._task_key(cycle_id)
            owner=self.state_store.task_round(task)
            if owner['lifecycle']=='archived':
                error=CoverageReportError('report_retired','The formal Build report has retired; view the final MR archive')
                error.archive_url='/cycles/'+cycle_id+'?round_number='+str(owner['round_number'])
                raise error
        state = self._read_state(cycle_id)
        for attempt in range(2):
            identity = self._state_identity(state)
            try:
                return self._load_state(cycle_id, state, defer_fixed_reference=defer_fixed_reference,
                                        validated_graphs=validated_graphs, source_file_id=source_file_id)
            except CoverageReportError:
                if attempt != 0:
                    raise
                newer_state = self._read_state(cycle_id)
                if self._state_identity(newer_state) == identity:
                    raise
                state = newer_state
        raise CoverageReportError("report_not_available", "Coverage report is unavailable")

    def _read_state(self, cycle_id: str) -> Mapping[str, object]:
        """Reads one persisted latest-success pointer as an immutable local snapshot."""

        try:
            return dict(self.state_store.get_state(cycle_id))
        except AnalysisStateStoreError as error:
            raise CoverageReportError(error.code, error.message) from error

    @staticmethod
    def _state_identity(state: Mapping[str, object]) -> Tuple[object, ...]:
        """Returns the fields that identify one immutable latest-success generation."""

        return (
            state.get("latest_success_generation"),
            state.get("latest_success_orchestration_sha256"),
            state.get("latest_success_cycle_input_sha256"),
            state.get("latest_success_current_build_id"),
        )

    def _load_state(
        self, cycle_id: str, state: Mapping[str, object], *, defer_fixed_reference=False,
        validated_graphs=None, source_file_id=None
    ) -> Dict[str, object]:
        """Reads report identity and publication time from the selected immutable success."""

        orchestration_sha = state["latest_success_orchestration_sha256"]
        cycle_input_sha = state["latest_success_cycle_input_sha256"]
        current_build_id = state["latest_success_current_build_id"]
        generation = state["latest_success_generation"]
        if (
            generation is None
            or not self._is_sha256(orchestration_sha)
            or not self._is_sha256(cycle_input_sha)
            or not self._is_uuid(current_build_id)
        ):
            raise CoverageReportError(
                "report_not_available", "Cycle does not have a completed coverage report"
            )

        orchestration_dir = self.orchestration_root / cycle_id / orchestration_sha
        self._validate_result_directory(
            orchestration_dir,
            "complete.json",
            "orchestration_input_sha256",
            orchestration_sha,
        )
        # A newer running attempt clears scheduler completed_at, but not this publication.
        published_at = self._load_orchestration_summary(orchestration_dir)["completed_at"]
        results = self._load_json(orchestration_dir / "results.json")
        cycle_reference = results.get("cycle_coverage_result")
        if not isinstance(cycle_reference, dict):
            raise CoverageReportError("report_result_invalid", "Cycle result reference is invalid")
        if cycle_reference.get("cycle_input_set_sha256") != cycle_input_sha:
            raise CoverageReportError("report_identity_mismatch", "Cycle result identity changed")

        cycle_dir = (
            self.cycle_coverage_root / cycle_id / current_build_id / cycle_input_sha
        )
        declared_directory = cycle_reference.get("output_directory")
        if not result_path_matches(self.analysis_root, declared_directory, cycle_dir):
            raise CoverageReportError("report_path_invalid", "Cycle result path is invalid")
        self._validate_reference(cycle_reference, cycle_dir)
        completion = self._validate_result_directory(
            cycle_dir, "complete.json", "cycle_input_set_sha256", cycle_input_sha
        )

        summary = self._load_json(cycle_dir / "summary.json")
        coverage = self._load_json(
            cycle_dir / "cumulative-line-coverage.json",
            max_bytes=MAX_CUMULATIVE_LINE_JSON_BYTES,
        )
        if (
            summary.get("status") != "complete"
            or summary.get("cycle_id") != cycle_id
            or summary.get("current_build_id") != current_build_id
            or summary.get("cycle_input_set_sha256") != cycle_input_sha
        ):
            raise CoverageReportError("report_identity_mismatch", "Cycle summary identity changed")
        mapping_evidence = None
        if coverage.get("schema_version") == 2:
            mapping_evidence = self._load_json(
                cycle_dir / "mapping-evidence.json",
                max_bytes=MAX_CUMULATIVE_EVIDENCE_JSON_BYTES,
            )
        try:
            changed_lines = decode_cumulative_lines(coverage, mapping_evidence)
        except ValueError as error:
            raise CoverageReportError(
                "report_format_unsupported", "Changed-line data is invalid"
            ) from error
        files = self._file_documents(summary, changed_lines)
        result = {
            "cycle_id": cycle_id,
            "generation": generation,
            "updated_at": published_at,
            "current_build_id": current_build_id,
            "orchestration_input_sha256": orchestration_sha,
            "cycle_input_set_sha256": cycle_input_sha,
            "summary": summary,
            "files": files,
            "changed_lines": changed_lines,
        }
        if summary.get('coverage_engine') == 'jacoco':
            from ioscoverage.storage.android_evidence import main_source_bindings
            try:
                fixed_directory = cycle_dir
                inputs = self._load_json(cycle_dir/'inputs.json') if 'inputs.json' in completion['outputs'] else {}
                if 'formal_format' in inputs or 'current_raw' in inputs:
                    from ioscoverage.analysis.android.publication import identity
                    from ioscoverage.storage.android_formal_contract import has_fixed_reference,resolve,validate_outputs,validate_evidence
                    if identity(inputs) != cycle_input_sha:
                        raise ValueError('Android formal input identity differs')
                    validate_outputs(inputs,completion['outputs'])
                    if defer_fixed_reference and has_fixed_reference(inputs):
                        # Only resolver discovery may defer external reads. Full
                        # report/file/snapshot readers retain their own validation.
                        return result
                    raw = resolve(self,inputs,full=False,validated_graphs=validated_graphs)
                    detail = validate_evidence(self,cycle_dir,inputs,raw=raw,summary=summary,
                                               source_file_id=source_file_id,full_sources=False)
                    if detail is not None:
                        result['build_source_detail'] = detail
                    if has_fixed_reference(inputs):
                        fixed_directory = raw['fixed_directory']
                    evidence_identity = dict(input_set_sha256=raw['reference']['input_set_sha256'],
                        export_sha256=raw['completion']['outputs']['line-evidence.json']['sha256'])
                else:
                    from ioscoverage.storage.android_formal_evidence import OUTPUT as DELTA_OUTPUT
                    from ioscoverage.storage.android_source_projection import validate_outputs
                    validate_outputs(inputs,completion['outputs'],supported=False)
                    if DELTA_OUTPUT in completion['outputs']:
                        raise ValueError('Android formal overlay lacks its versioned contract')
                    evidence_identity = dict(input_set_sha256=cycle_input_sha,
                        export_sha256=completion['outputs']['line-evidence.json']['sha256'])
                index = self._load_json(fixed_directory / 'source-index.json')
                from .android_measurability import validate_result
                scope_context = validate_result(self, cycle_dir, inputs, index)
                bindings = main_source_bindings(index)
                compiled = {}
                if 'source-classification.json' in completion['outputs']:
                    from ioscoverage.analysis.android.source_classification import verified_lines
                    for (root,path,number),reason in verified_lines(
                            self._load_json(cycle_dir/'source-classification.json'),index,allow_legacy=True).items():
                        if path in bindings and bindings[path]['source_root_id'] == root:
                            compiled[path,number] = reason
                result['android_evidence'] = dict(source_bindings=bindings,
                    compiled_exclusions=compiled,evidence_identity=evidence_identity,measurability=scope_context)
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise CoverageReportError('report_result_invalid', 'Android report evidence is invalid') from error
        return result

    def _file_documents(
        self, summary: Mapping[str, object], changed_lines: List[object]
    ) -> List[Dict[str, object]]:
        """Builds stable file IDs and rejects paths outside repository-relative semantics."""

        per_file = summary.get("per_file")
        if not isinstance(per_file, list):
            raise CoverageReportError("report_format_unsupported", "Per-file summary is invalid")
        line_paths = set()
        for item in changed_lines:
            if not isinstance(item, dict):
                raise CoverageReportError("report_format_unsupported", "Changed-line item is invalid")
            line_paths.add(self._safe_repo_path(item.get("repo_relative_path")))
        files = []
        for item in per_file:
            if not isinstance(item, dict):
                raise CoverageReportError("report_format_unsupported", "File summary is invalid")
            path = self._safe_repo_path(item.get("repo_relative_path"))
            if path not in line_paths and int(item.get("changed_new_side", 0)) > 0:
                raise CoverageReportError("report_identity_mismatch", "File summary has no lines")
            files.append(
                {
                    "file_id": hashlib.sha256(path.encode("utf-8")).hexdigest(),
                    "repo_relative_path": path,
                    "git_status": item.get("git_status"),
                    "changed_new_side": item.get("changed_new_side"),
                    "measurable": item.get("measurable"),
                    "covered": item.get("covered"),
                    "uncovered": item.get("uncovered"),
                    "not_measurable": item.get("not_measurable"),
                    "unknown": item.get("unknown"),
                    "deleted_excluded": item.get("deleted_excluded"),
                }
            )
        return sorted(files, key=lambda item: item["repo_relative_path"])

    def _line_document(self, item: object) -> Dict[str, object]:
        """Projects one changed line and auditable current/historical region sources."""

        if not isinstance(item, dict):
            raise CoverageReportError("report_format_unsupported", "Changed-line item is invalid")
        if item.get("coverage_engine") == "jacoco":
            return {
                "new_line_number": item.get("new_line_number"),
                "source_text": item.get("source_text"),
                "source_text_sha256": item.get("source_text_sha256"),
                "state": item.get("state"), "reason": item.get("reason"),
                **({'proof_kind':item['proof_kind']} if item.get('proof_kind') is not None else {}),
                "coverage_source": (("mixed" if (item.get('instruction_evidence') or {}).get('covered',0) > 0 else "historical_inheritance")
                                    if (item.get('instruction_evidence') or {}).get('historical_evidence') else "current_build") if item.get("state") == "covered" else "none",
                "coverage_engine": "jacoco", "regions": [],
                "instruction_evidence": item.get("instruction_evidence"),
            }
        regions = item.get("regions")
        if not isinstance(regions, list):
            regions = []
        region_documents = []
        source_kinds = set()
        for decision in regions:
            if not isinstance(decision, dict) or not isinstance(
                decision.get("current_region"), dict
            ):
                raise CoverageReportError("report_format_unsupported", "Region item is invalid")
            region = decision["current_region"]
            source = decision.get("source") if isinstance(decision.get("source"), dict) else None
            source_document = None
            if source is not None:
                kind = source.get("kind")
                if kind == "current_build":
                    normalized_kind = "current_build"
                elif kind == "inherited_build":
                    normalized_kind = "historical_inheritance"
                else:
                    raise CoverageReportError(
                        "report_format_unsupported", "Region source kind is invalid"
                    )
                source_kinds.add(normalized_kind)
                source_document = {
                    "kind": normalized_kind,
                    "build_id": source.get("build_id"),
                    "input_set_sha256": source.get("input_set_sha256"),
                    "git_sha": source.get("git_sha"),
                }
            region_documents.append(
                {
                    "start_line": region.get("start_line"),
                    "start_column": region.get("start_column"),
                    "end_line": region.get("end_line"),
                    "end_column": region.get("end_column"),
                    "count": region.get("count"),
                    "covered": bool(decision.get("covered")),
                    "reason": decision.get("reason"),
                    "source": source_document,
                }
            )
        if source_kinds == {"current_build"}:
            classification = "current_build"
        elif source_kinds == {"historical_inheritance"}:
            classification = "historical_inheritance"
        elif len(source_kinds) > 1:
            classification = "mixed"
        else:
            classification = "none"
        return {
            "new_line_number": item.get("new_line_number"),
            "source_text": item.get("source_text"),
            "source_text_sha256": item.get("source_text_sha256"),
            "state": item.get("state"),
            "reason": item.get("reason"),
            "coverage_source": classification,
            "regions": region_documents,
        }

    def _validate_result_directory(
        self,
        directory: Path,
        completion_name: str,
        identity_field: str,
        identity_value: str,
    ) -> Dict[str, object]:
        """Verifies exact outputs, excluding only the result-root completion record."""

        if not directory.is_dir() or directory.is_symlink():
            raise CoverageReportError("report_not_available", "Coverage result is missing")
        completion = self._load_json(directory / completion_name)
        if (
            completion.get("status") != "complete"
            or completion.get(identity_field) != identity_value
            or not isinstance(completion.get("outputs"), dict)
        ):
            raise CoverageReportError("report_completion_invalid", "Coverage completion is invalid")
        outputs = completion["outputs"]
        actual = {
            path.relative_to(directory).as_posix()
            for path in directory.rglob("*")
            if path.is_file() and path != directory / completion_name
        }
        if actual != set(outputs):
            raise CoverageReportError("report_completion_invalid", "Coverage output set changed")
        for relative, descriptor in outputs.items():
            safe = self._safe_relative_name(relative)
            if not isinstance(descriptor, dict):
                raise CoverageReportError("report_completion_invalid", "Coverage identity is invalid")
            size, digest = self._file_identity(directory / safe)
            if size != descriptor.get("size") or digest != descriptor.get("sha256"):
                raise CoverageReportError("report_completion_invalid", "Coverage output changed")
        return completion

    def _validate_reference(self, reference: Mapping[str, object], directory: Path, completion_name: str = "complete.json") -> None:
        """Checks the orchestration pointer to the cumulative completion and summary."""

        for key, filename in (("completion", completion_name), ("summary", "summary.json")):
            descriptor = reference.get(key)
            if not isinstance(descriptor, dict):
                raise CoverageReportError("report_result_invalid", "Cycle reference is invalid")
            size, digest = self._file_identity(directory / filename)
            if size != descriptor.get("size") or digest != descriptor.get("sha256"):
                raise CoverageReportError("report_result_invalid", "Cycle reference changed")

    def _load_orchestration_summary(self, directory: Path) -> Dict[str, object]:
        """Load the persisted summary with the publication time required by report readers."""

        summary = self._load_json(directory / "summary.json")
        published_at = summary.get("completed_at")
        if not isinstance(published_at, str) or not published_at:
            raise CoverageReportError("report_format_unsupported", "Report publication time is invalid")
        return summary

    def _load_json(self, path: Path, max_bytes: int = None) -> Dict[str, object]:
        """Loads a bounded regular object; only cumulative lines get a larger budget."""

        if max_bytes is None:
            max_bytes = MAX_REPORT_JSON_BYTES
        if not path.is_file() or path.is_symlink():
            raise CoverageReportError("report_file_missing", "Coverage report file is missing")
        try:
            if path.stat().st_size > max_bytes:
                raise CoverageReportError("report_file_too_large", "Coverage report is too large")
            payload = json.loads(path.read_text(encoding="utf-8"))
        except CoverageReportError:
            raise
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise CoverageReportError("report_file_invalid", "Coverage report is invalid") from error
        if not isinstance(payload, dict):
            raise CoverageReportError("report_file_invalid", "Coverage report must be an object")
        return payload

    def _file_identity(self, path: Path) -> Tuple[int, str]:
        """Hashes one required regular non-symlink file."""

        if not path.is_file() or path.is_symlink():
            raise CoverageReportError("report_file_missing", "Coverage report file is missing")
        digest = hashlib.sha256()
        size = 0
        try:
            with path.open("rb") as source:
                while True:
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    digest.update(chunk)
        except OSError as error:
            raise CoverageReportError("report_file_invalid", "Coverage report cannot be read") from error
        return size, digest.hexdigest()

    def _safe_relative_name(self, value: object) -> str:
        """Rejects completion entries capable of escaping their immutable directory."""

        if not isinstance(value, str) or not value:
            raise CoverageReportError("report_path_invalid", "Coverage output path is invalid")
        path = PurePosixPath(value)
        if path.is_absolute() or path.as_posix() != value or ".." in path.parts:
            raise CoverageReportError("report_path_invalid", "Coverage output path is unsafe")
        return value

    def _safe_repo_path(self, value: object) -> str:
        """Accepts only exact repository-relative paths already present in Git evidence."""

        if not isinstance(value, str) or not value:
            raise CoverageReportError("report_path_invalid", "Repository path is invalid")
        path = PurePosixPath(value)
        if path.is_absolute() or path.as_posix() != value or ".." in path.parts:
            raise CoverageReportError("report_path_invalid", "Repository path is unsafe")
        return value

    def _normalize_uuid(self, value: str) -> str:
        """Requires one canonical Cycle UUID before deriving any result path."""

        try:
            normalized = str(uuid.UUID(value))
        except (ValueError, AttributeError, TypeError) as error:
            raise CoverageReportError("invalid_uuid", "cycle_id must be a UUID") from error
        if normalized != value:
            raise CoverageReportError("invalid_uuid", "cycle_id must be canonical")
        return normalized

    def _is_uuid(self, value: object) -> bool:
        """Returns whether a value is one canonical UUID string."""

        try:
            return isinstance(value, str) and str(uuid.UUID(value)) == value
        except (ValueError, AttributeError, TypeError):
            return False

    def _is_sha256(self, value: object) -> bool:
        """Returns whether a value is one lowercase SHA-256 identity."""

        return isinstance(value, str) and SHA256_PATTERN.fullmatch(value) is not None
