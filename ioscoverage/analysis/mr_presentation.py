"""Read-only current-MR projection from independent, verified Build evidence."""

import hashlib
import copy
from collections import Counter
from pathlib import PurePosixPath

from ioscoverage.analysis.diff.git_diff_parser import GitDiffParseError
from ioscoverage.storage.coverage_store import CoverageStoreError
from ioscoverage.analysis.mapping.coverage_export import (
    CoverageExportError, fixed_git_sources, normalize_coverage_export, regions_for_source_line,
)
from ioscoverage.analysis.mapping.source_region import (
    SourceRegionMappingError, build_file_line_mapping, select_file_diff,
)
from ioscoverage.analysis.mapping.mr_file_identity import fixed_diff, unique_rename
from ioscoverage.analysis.mapping.mr_lines import verified_line_mapping
from ioscoverage.analysis.mapping.file_classification import is_non_instrumented_file
from ioscoverage.analysis.mapping.source_non_executable import non_executable_lines, supports_non_executable_classification
from ioscoverage.analysis.mapping.jvm_source_non_executable import JVM_SUFFIXES
from ioscoverage.integrations.git_repository import GitRepositoryError

LOCAL_ERRORS = (CoverageStoreError, GitRepositoryError, GitDiffParseError, SourceRegionMappingError, CoverageExportError,
                UnicodeError, ValueError, KeyError, TypeError, IndexError)
STATES = ("covered", "uncovered", "not_measurable", "unknown")


def counts(lines, *, coverage_available):
    """Counts MR states and derives coverage without reusing a Build denominator."""

    states = Counter(line["state"] for line in lines)
    measurable = states["covered"] + states["uncovered"] if coverage_available else 0
    return {"changed_new_side": len(lines), **{state: states[state] for state in STATES},
            "measurable": measurable,
            "changed_line_coverage_percent": states["covered"] / measurable * 100 if measurable else None}


def observed_line_evidence(line):
    """Reads compiled measurement and any actual hit from a verified formal line."""

    instructions = line.get("instruction_evidence")
    if instructions is not None:
        covered = instructions.get("covered", 0)
        return (covered + instructions.get("missed", 0) > 0,
                covered > 0 or bool(instructions.get("historical_evidence")))
    regions = line.get("regions", ())
    return bool(regions), any(region["covered"] or (region.get("count") or 0) > 0 for region in regions)


def exclude_snapshot_non_executable(snapshot, source_loader, *, mark_evidence=False):
    """Excludes proven configuration/resource data and syntax-only lines from strict MR display.

    Formal reports stay immutable. Full fixed source supplies lexical context;
    missing source leaves the verified report decision intact and permits retry.
    The Cycle evidence flags require the report row to match that fixed source.
    """

    result = copy.deepcopy(snapshot)
    changed = False
    for file in result["files"]:
        non_instrumented = is_non_instrumented_file(file["repo_relative_path"])
        if not mark_evidence and not non_instrumented and not supports_non_executable_classification(file["repo_relative_path"]):
            continue
        detail = result["details"][file["file_id"]]
        try:
            source = source_loader(file["repo_relative_path"])
            excluded = non_executable_lines(file["repo_relative_path"], source)
            source_lines = source.splitlines()
        except LOCAL_ERRORS:
            result["retryable"] = True
            continue
        file_changed = False
        for line in detail["lines"]:
            reason = "non_instrumented_file_type" if non_instrumented else excluded.get(line["new_line_number"])
            if PurePosixPath(file['repo_relative_path']).suffix in JVM_SUFFIXES and line.get('instruction_evidence'):
                continue
            if reason:
                line.update(state="not_measurable", reason=reason, regions=[], coverage_source="none")
                line.pop("evidence", None)
                file_changed = changed = True
            elif mark_evidence and line["state"] == "uncovered":
                number = line["new_line_number"]
                if 0 < number <= len(source_lines) and source_lines[number - 1] == line.get("source_text"):
                    measured, hit = observed_line_evidence(line)
                    if hit:
                        line["_partial_hit"] = True
                    elif measured:
                        line["_mark_evidence"] = True
        if file_changed:
            file.update(counts(detail["lines"], coverage_available=True))
            detail["file"] = file
    if changed:
        lines = [line for detail in result["details"].values() for line in detail["lines"]]
        result["summary"] = {**result["summary"], **counts(lines, coverage_available=True)}
        if "covered_with_inherited_evidence" in result["summary"]:
            result["summary"]["covered_with_inherited_evidence"] = sum(
                line["state"] == "covered" and line["coverage_source"] in ("historical_inheritance", "mixed")
                for line in lines)
    return result


class MergeRequestPresentation:
    """Owns one request's fixed Git sources, line maps and per-Build LLVM evidence."""

    def __init__(self, repository, definition, coverage_store):
        """Uses only the registry-selected repository and existing immutable store."""

        self.repository, self.definition, self.coverage_store = repository, definition, coverage_store

    def android_raw_coordinates(self, cycle_id, diff, build_ids):
        """Bound raw residency by full fixed-Git mappings, before loading any raw.

        This is only a query superset, never an evidence or source-binding proof.
        A failed mapping leaves that Build unbounded so the ordinary projector
        retains its existing failure/retry decisions. Nothing outlives this owner.
        """

        coordinates = {}
        self.retryable, self.rename_checks = False, {}
        if not build_ids:
            return coordinates
        try:
            current_diff = self._diff(diff['base_sha'], diff['head_sha'])
            current = [(change, self.repository.source(diff['head_sha'], change.new_path))
                       for change in current_diff if change.new_path and not change.binary
                       and change.changed_new_lines and not is_non_instrumented_file(change.new_path)]
        except LOCAL_ERRORS:
            return coordinates
        for build_id in build_ids:
            try:
                build = self.coverage_store.get_build(build_id)
                if build['cycle_id'] != cycle_id or build['artifact_state'] != 'ready':
                    continue
                entry = dict(build=build, target_sha=diff['head_sha'],
                    source=lambda path, sha=build['git_sha']: self.repository.source(sha, path),
                    diff=self._diff(build['git_sha'], diff['head_sha']))
                needed = set()
                for change, source in current:
                    mapped = self._file_evidence(change.new_path, source, entry)
                    if mapped is None:
                        raise ValueError('unbounded MR raw coordinates')
                    if not mapped.get('new'):
                        needed.update((mapped['path'], mapped['mapping'][number])
                                      for number in change.changed_new_lines if number in mapped['mapping'])
                coordinates[build_id] = frozenset(needed)
            except LOCAL_ERRORS:
                continue
        return coordinates

    def project(self, cycle_id, diff, evidence, published=None):
        """Maps each independent Build directly to current code, never via the last MR."""

        coverage_available = bool(evidence) or published is not None
        self.repository.validate_build_snapshot(diff["head_sha"], diff["start_sha"], diff["base_sha"])
        self.retryable = False
        self.rename_checks = {}
        current_diff = self._diff(diff["base_sha"], diff["head_sha"])
        prepared = []
        current_bindings = {}
        if published is not None:
            # Formal ownership survives an unavailable independent completion.
            current_bindings = published.get('source_bindings')
            if current_bindings is None:
                current_bindings = next(((item.get('payload') or {}).get('source_bindings',{}) for item in evidence
                    if item.get('build_id') == published['build_id'] and item.get('payload')), {})
        for item in evidence:
            try:
                build = self.coverage_store.get_build(item["build_id"])
                if build["cycle_id"] != cycle_id or build["artifact_state"] != "ready":
                    raise ValueError("evidence ownership")
                inputs = item.get("inputs", {})
                if (item.get('payload') or {}).get('coverage_engine') == 'jacoco' and self.definition.platform == 'android':
                    if inputs.get('cycle_id') != cycle_id or inputs.get('build_id') != build['id'] or inputs.get('manifest_sha256') != build['manifest_sha256']:
                        raise ValueError('Android evidence identity differs')
                    if published is not None:
                        selected = self.coverage_store.get_build(published['build_id'])
                        a, b = build['manifest'], selected['manifest']
                        if any(a[k] != b[k] for k in ('variant','application_id','process_scope','scope_policy','jacoco_version')):
                            continue
                    prepared.append(dict(build=build,item=item,android=item['payload']['lines'],
                        compiled_exclusions=item['payload'].get('compiled_exclusions',{}),
                        source_bindings=item['payload'].get('source_bindings',{}),current_bindings=current_bindings,
                        binding_required=published is not None and 'source_bindings' in published and selected['git_sha'] == diff['head_sha'],
                        current_build=published is not None and published['build_id'] == build['id'] and build['git_sha'] == diff['head_sha'],
                        source=lambda path,sha=build['git_sha']:self.repository.source(sha,path),
                        target_sha=diff['head_sha'],diff=self._diff(build['git_sha'],diff['head_sha'])))
                    continue
                identity = inputs.get("build", {})
                if item.get("payload") is None or inputs.get("cycle_id") != cycle_id or inputs.get("build_id") != build["id"]:
                    raise ValueError("evidence unavailable")
                if any(identity.get(field) != build.get(field) for field in
                       ("git_sha", "target_sha_at_build", "merge_base_sha", "manifest_sha256", "coverage_binary")):
                    raise ValueError("evidence Build changed")
                sha = build["git_sha"]
                paths, source = fixed_git_sources(
                    lambda label, args: self.repository._run(args[3:]),
                    self.repository.path, sha, "mr")
                coverage = normalize_coverage_export(item["payload"], self.repository.path, paths, source,
                    self.definition.compiler_repository_names or (self.repository.path.name,))
                prepared.append({"build": build, "item": item, "coverage": coverage, "source": source,
                                 "target_sha": diff["head_sha"], "diff": self._diff(sha, diff["head_sha"])})
            except LOCAL_ERRORS:
                self.retryable = True
                prepared.append(None)
        if published is not None:
            try:
                build = self.coverage_store.get_build(published["build_id"])
                if build["cycle_id"] != cycle_id or build["artifact_state"] != "ready":
                    raise ValueError("published evidence ownership")
                prepared.append({"build": build, "source": lambda path, sha=build["git_sha"]: self.repository.source(sha, path),
                    "evidence_identity": published.get('evidence_identity'),
                    "compiled_exclusions": published.get('compiled_exclusions',{}),
                    "source_bindings": published.get('source_bindings',{}),
                    "current_bindings": current_bindings,
                    "published": {detail["file"]["repo_relative_path"]: {
                        line["new_line_number"]: line for line in detail["lines"]}
                        for detail in published["details"].values()},
                    "target_sha": diff["head_sha"], "diff": self._diff(build["git_sha"], diff["head_sha"])})
            except LOCAL_ERRORS:
                self.retryable = True
                prepared.append(None)
        files, details = [], {}
        for changed in current_diff:
            if changed.new_path is None or changed.binary or not changed.changed_new_lines:
                continue
            path = changed.new_path
            lines = []
            try:
                current = self.repository.source(diff["head_sha"], path)
                current_lines = current.splitlines()
                non_instrumented = is_non_instrumented_file(path)
                excluded = non_executable_lines(path, current)
                decisions = [] if non_instrumented else [self._file_evidence(path, current, entry) for entry in prepared]
                for number in changed.changed_new_lines:
                    if not 0 < number <= len(current_lines):
                        raise ValueError("current range")
                    options = [self._line_evidence(number, decision) for decision in decisions]
                    hit = next((value for value in options if value["state"] == "covered"), None)
                    if non_instrumented:
                        decision = {"state": "not_measurable", "reason": "non_instrumented_file_type"}
                    elif number in excluded and not (PurePosixPath(path).suffix in JVM_SUFFIXES and
                            any(value.get('measured') or value['state'] == 'covered' for value in options)):
                        decision = {"state": "not_measurable", "reason": excluded[number]}
                    elif hit is not None:
                        decision = hit
                    elif any(value.get('compiled_non_measurable') for value in options) and not any(value.get('measured') for value in options):
                        value = next(value for value in options if value.get('compiled_non_measurable'))
                        decision = dict(state='not_measurable',reason=value['reason'])
                    elif any(value.get('current_measured') for value in options):
                        # A failed historical source cannot erase verified current instructions.
                        decision = {'state': 'uncovered', 'reason': 'no_applicable_complete_hit'}
                    elif any(value["state"] == "unknown" for value in options):
                        decision = {"state": "unknown", "reason": "mapping_or_evidence_unavailable"}
                    elif any(value.get("measured") for value in options):
                        decision = {"state": "uncovered", "reason": "no_applicable_complete_hit"}
                    elif any(value["state"] == "not_measurable" for value in options):
                        decision = {"state": "not_measurable", "reason": "unchanged_compiler_classification"}
                    else:
                        decision = {"state": "uncovered", "reason": "no_applicable_complete_hit"}
                    if decision["state"] == "uncovered":
                        if any(value.get("partial_hit") for value in options):
                            decision["_partial_hit"] = True
                        elif any(value.get("measured") or value.get("mark_measured") for value in options):
                            decision["_mark_evidence"] = True
                    lines.append({"new_line_number": number, "source_text": current_lines[number - 1],
                                  "regions": [], "coverage_source": "none", **decision})
            except LOCAL_ERRORS:
                self.retryable = True
                lines = [{"new_line_number": number, "state": "unknown", "coverage_source": "none",
                          "regions": [], "reason": "file_data_unavailable"} for number in changed.changed_new_lines]
            file_id = hashlib.sha256(path.encode()).hexdigest()
            descriptor = {"file_id": file_id, "repo_relative_path": path,
                          **counts(lines, coverage_available=coverage_available)}
            files.append(descriptor)
            details[file_id] = {"file": descriptor, "lines": lines}
        all_lines = [line for detail in details.values() for line in detail["lines"]]
        return {"files": files, "summary": counts(all_lines, coverage_available=coverage_available),
                "details": details, "retryable": self.retryable}

    def _diff(self, old_sha, new_sha):
        """Parses only the registry repository's deterministic fixed-object diff."""

        return fixed_diff(self.repository, old_sha, new_sha)

    def _file_evidence(self, path, current, entry):
        """Resolves only a Git unchanged path or one-to-one rename; never searches text."""

        if entry is None:
            return None
        try:
            change = select_file_diff(path, entry["diff"])
            if change is not None and change.status == "T":
                return None
            if change is not None and change.status == "A":
                return {"new": True}
            if change is not None and change.status == "R" and not unique_rename(
                    self.repository, change, entry["diff"], entry["build"]["git_sha"],
                    entry["target_sha"], self.rename_checks):
                return None
            historical_path = change.old_path if change else path
            old = entry["source"](historical_path)
            mapping = build_file_line_mapping(path, old, current, change)
            valid, ambiguous = verified_line_mapping(old, current, mapping.current_to_historical_lines)
            return {**entry, "path": historical_path, "current_path": path, "exact_source": old == current,
                    "old": old.splitlines(), "mapping": valid, "ambiguous": ambiguous}
        except LOCAL_ERRORS:
            self.retryable = True
            return None

    def _line_evidence(self, number, entry):
        """Requires a complete same-Build line hit; edits never inherit an old gray state."""

        if entry is None or number in entry.get("ambiguous", ()):
            return {"state": "unknown"}
        if entry.get("new") or number not in entry["mapping"]:
            return {"state": "uncovered"}
        path = entry["path"]
        if 'android' in entry:
            expected = entry.get('current_bindings',{}).get(entry.get('current_path',path))
            actual = entry.get('source_bindings',{}).get(path)
            if (expected is None and entry.get('binding_required')) or (expected is not None and actual != expected):
                return {'state':'unknown'}
            line = entry['android'].get((path,entry['mapping'][number]))
            if line is None:
                reason = entry.get('compiled_exclusions',{}).get((path,entry['mapping'][number]))
                if reason and entry.get('current_build') and entry.get('exact_source') and expected is not None and actual == expected:
                    return dict(state='not_measurable',reason=reason,compiled_non_measurable=True)
                return {'state':'unknown'}
            if line['covered'] <= 0 or line['missed'] != 0 or line['state'] != 'covered':
                return {'state':'uncovered','measured':True,
                        'current_measured':entry.get('current_build',False), 'partial_hit': line['covered'] > 0}
            return dict(state='covered',coverage_source='current_build' if entry.get('current_build') else 'historical_inheritance',evidence=dict(
                build_id=entry['build']['id'],git_sha=entry['build']['git_sha'],
                input_set_sha256=entry['item']['input_set_sha256'],export_sha256=entry['item']['export_sha256'],
                source_root_id=line['source_root_id'],historical_line=line['line']))
        if "published" in entry:
            line = entry["published"].get(path, {}).get(entry["mapping"][number])
            # Compiler exclusions belong to the exact current source and owner,
            # not to unchanged historical text or a previous gray presentation.
            reason = entry.get('compiled_exclusions',{}).get((path,entry['mapping'][number]))
            binding = entry.get('source_bindings',{}).get(path)
            raw = (line or {}).get('instruction_evidence') or {}
            if (reason and entry['build']['git_sha'] == entry['target_sha'] and entry.get('exact_source')
                    and binding is not None and binding == entry.get('current_bindings',{}).get(entry.get('current_path',path))
                    and raw.get('covered',0) + raw.get('missed',0) == 0):
                return dict(state='not_measurable',reason=reason,compiled_non_measurable=True)
            if line and line.get('coverage_engine') == 'jacoco':
                raw = line.get('instruction_evidence') or {}
                if line['state'] == 'covered' and raw.get('covered',0) > 0 and raw.get('missed') == 0 and entry.get('evidence_identity'):
                    return dict(state='covered',coverage_source='historical_inheritance',evidence=dict(
                        build_id=entry['build']['id'],git_sha=entry['build']['git_sha'],
                        **entry['evidence_identity']))
                measured, partial_hit = observed_line_evidence(line)
                return {'state':'uncovered','measured':measured,
                        'current_measured':measured and entry['build']['git_sha'] == entry['target_sha'],
                        'partial_hit': partial_hit}
            if line and line["state"] == "covered" and line["regions"] and all(region["covered"] for region in line["regions"]):
                return {"state": "covered", "coverage_source": line["coverage_source"], "regions": line["regions"]}
            if line and line["state"] == "uncovered":
                measured, partial_hit = observed_line_evidence(line)
                return {"state": "uncovered", "mark_measured": measured, "partial_hit": partial_hit}
            return {"state": "uncovered"}
        coverage = entry["coverage"]
        if path in coverage.conflicted_paths:
            return {"state": "unknown"}
        related, error = regions_for_source_line(coverage.regions_by_path.get(path, ()),
                                                entry["mapping"][number], entry["old"])
        if error:
            return {"state": "unknown"}
        if not related:
            return {"state": "not_measurable"}
        if not all(region.count > 0 for region in related):
            return {"state": "uncovered", "measured": True, "partial_hit": any(region.count > 0 for region in related)}
        return {"state": "covered", "coverage_source": "historical_inheritance",
                "evidence": {"build_id": entry["build"]["id"], "git_sha": entry["build"]["git_sha"],
                             "input_set_sha256": entry["item"]["input_set_sha256"],
                             "export_sha256": entry["item"]["export_sha256"],
                             **({"reported_at": entry["item"]["updated_at"]} if entry["item"].get("updated_at") else {})}}
