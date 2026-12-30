"""Read-only current-MR projection from independent, verified Build evidence."""

import hashlib
import copy
from collections import Counter
import json
from pathlib import PurePosixPath

from ioscoverage.analysis.diff.git_diff_parser import GitDiffParseError
from ioscoverage.storage.coverage_store import CoverageStoreError
from ioscoverage.analysis.mapping.coverage_export import (
    CoverageExportError, fixed_git_sources, normalize_coverage_export, regions_for_source_line,
)
from ioscoverage.analysis.mapping.source_region import (
    SourceRegionMappingError, build_file_line_mapping, select_file_diff,
)
from ioscoverage.analysis.mapping.llvm_line_counts import effective_line_counts
from ioscoverage.analysis.mapping.mr_file_identity import fixed_diff, unique_rename
from ioscoverage.analysis.mapping.mr_lines import verified_line_mapping
from ioscoverage.analysis.mapping.file_classification import is_non_instrumented_file
from ioscoverage.analysis.mapping.source_non_executable import non_executable_lines, supports_non_executable_classification
from ioscoverage.analysis.mapping.jvm_source_non_executable import JVM_SUFFIXES
from ioscoverage.integrations.git_repository import GitRepositoryError
from ioscoverage.storage.mr_line_state import source_digest

LOCAL_ERRORS = (CoverageStoreError, GitRepositoryError, GitDiffParseError, SourceRegionMappingError, CoverageExportError,
                UnicodeError, ValueError, KeyError, TypeError, IndexError)
STATES = ("covered", "uncovered", "not_measurable", "unknown")


def confirmed_fact(option):
    """Only verified outcomes can be reused independently of a compiler export."""
    if option["state"] == "covered":
        return "covered"
    if option.get("partial_hit"):
        return "partial"
    if option.get("measured") or option.get("mark_measured"):
        return "measured"
    if option.get("retain_exclusion"):
        return "excluded"
    return None


def decide_line(options, exclusion=None):
    """A failed historical match has no vote on a verified current coordinate."""
    if exclusion:
        return dict(state="not_measurable", reason=exclusion)
    hit = max((option for option in options if option["state"] == "covered"),
              key=lambda option: option.get("coverage_source") == "current_build", default=None)
    if hit is not None:
        return {key: value for key, value in hit.items() if key != "formal_regions"}
    facts = {confirmed_fact(option) for option in options}
    if "partial" in facts:
        return dict(state="uncovered", partially_covered=True, reason="no_applicable_complete_hit")
    if "measured" in facts:
        return dict(state="uncovered", _mark_evidence=True, reason="no_applicable_complete_hit")
    gray = next((option for option in options if option["state"] == "not_measurable"), None)
    if gray is not None:
        return dict(state="not_measurable", reason=gray.get("reason") or "unchanged_compiler_classification")
    return dict(state="uncovered", reason="no_applicable_complete_hit")


def android_scope(build):
    fields = ("variant", "application_id", "process_scope", "scope_policy", "jacoco_version")
    manifest = build["manifest"]
    return source_digest(json.dumps([manifest[field] for field in fields], separators=(",", ":")))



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
                        line["partially_covered"] = True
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

    def __init__(self, repository, definition, coverage_store, line_state=None, *, classification=None):
        """Uses only the registry-selected repository and existing immutable store."""

        self.repository, self.definition, self.coverage_store = repository, definition, coverage_store
        self.line_state = line_state
        from ioscoverage.analysis.android.measurability import Classifier
        self.classifier = Classifier(classification) if getattr(definition, 'platform', None) == 'android' else None
        self._fixed_diffs = {}

    def _source(self, sha, path):
        """Keep Android scope/compiler identity on exact fixed-blob bytes."""
        if self.classifier is not None and hasattr(self.repository,'source_bytes'):
            return self.repository.source_bytes(sha,path).decode('utf-8')
        return self.repository.source(sha,path)

    def _compact_digest(self, source):
        """Retain existing text-mode compact anchors without relaxing byte equality."""
        if self.classifier is not None:
            source=source.replace('\r\n','\n').replace('\r','\n')
        return source_digest(source)

    def android_raw_coordinates(self, cycle_id, diff, build_ids):
        """Bound raw residency by full fixed-Git mappings, before loading any raw.

        This is only a query superset, never an evidence or source-binding proof.
        A failed mapping leaves that Build unbounded so the ordinary projector
        retains its existing failure/retry decisions. Nothing outlives this owner.
        """

        coordinates = {}
        self._fixed_diffs.clear()
        self.retryable, self.rename_checks = False, {}
        if not build_ids:
            return coordinates
        try:
            current_diff = self._diff(diff['base_sha'], diff['head_sha'])
            current = [(change, self._source(diff['head_sha'], change.new_path))
                       for change in current_diff if change.new_path and not change.binary
                       and change.changed_new_lines]
        except LOCAL_ERRORS:
            return coordinates
        for build_id in build_ids:
            try:
                build = self.coverage_store.get_build(build_id)
                if build['cycle_id'] != cycle_id or build['artifact_state'] != 'ready':
                    continue
                entry = dict(build=build, target_sha=diff['head_sha'],
                    source=lambda path, sha=build['git_sha']: self._source(sha, path),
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

    def project(self, cycle_id, diff, evidence, published=None, *, exact_formal=False):
        """Maps each independent Build directly to current code, never via the last MR."""

        coverage_available = bool(evidence) or published is not None or self.line_state is not None
        self.repository.validate_build_snapshot(diff["head_sha"], diff["start_sha"], diff["base_sha"])
        self._fixed_diffs.clear()
        self.retryable = False
        self.rename_checks = {}
        current_diff = self._diff(diff["base_sha"], diff["head_sha"])
        prepared = []
        current_bindings = {}
        selected = None
        scope = ""
        binding_required = False
        if published is not None and getattr(self.definition, "platform", None) == "android":
            try:
                selected = self.coverage_store.get_build(published["build_id"])
                if selected["cycle_id"] != cycle_id:
                    raise ValueError("Android report belongs to another Cycle")
                scope = android_scope(selected)
                binding_required = "source_bindings" in published and selected["git_sha"] == diff["head_sha"]
            except LOCAL_ERRORS:
                selected = None
                self.retryable = True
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
                current_build = (published is not None and build["id"] == published["build_id"]
                                 and build["git_sha"] == diff["head_sha"])
                inputs = item.get("inputs", {})
                if (item.get('payload') or {}).get('coverage_engine') == 'jacoco' and self.definition.platform == 'android':
                    if inputs.get('cycle_id') != cycle_id or inputs.get('build_id') != build['id'] or inputs.get('manifest_sha256') != build['manifest_sha256']:
                        raise ValueError('Android evidence identity differs')
                    build_scope = android_scope(build) if selected is not None or self.line_state is not None else ""
                    if published is not None and (selected is None or build_scope != scope):
                        continue
                    prepared.append(dict(build=build,item=item,android=item['payload']['lines'],
                        compiled_exclusions=item['payload'].get('compiled_exclusions',{}),
                        source_bindings=item['payload'].get('source_bindings',{}),current_bindings=current_bindings,
                        binding_required=binding_required, scope=build_scope,
                        current_build=current_build,
                        source=lambda path,sha=build['git_sha']:self._source(sha,path),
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
                    self.definition.compiler_repository_names or (self.repository.path.name,), include_segments=True)
                prepared.append({"build": build, "item": item, "coverage": coverage, "source": source,
                                 "current_build": current_build,
                                 "target_sha": diff["head_sha"], "diff": self._diff(sha, diff["head_sha"])})
            except LOCAL_ERRORS:
                self.retryable = True
                prepared.append(None)
        if published is not None:
            try:
                build = self.coverage_store.get_build(published["build_id"])
                if build["cycle_id"] != cycle_id or build["artifact_state"] != "ready":
                    raise ValueError("published evidence ownership")
                prepared.append({"build": build, "source": lambda path, sha=build["git_sha"]: self._source(sha, path),
                    "evidence_identity": published.get('evidence_identity'),
                    "compiled_exclusions": published.get('compiled_exclusions',{}),
                    "source_bindings": published.get('source_bindings',{}),
                    "current_bindings": current_bindings, "binding_required": binding_required, "scope": scope,
                    "exact_formal": exact_formal,
                    "published": {detail["file"]["repo_relative_path"]: {
                        line["new_line_number"]: line for line in detail["lines"]}
                        for detail in published["details"].values()},
                    "target_sha": diff["head_sha"], "diff": self._diff(build["git_sha"], diff["head_sha"])})
            except LOCAL_ERRORS:
                self.retryable = True
                prepared.append(None)
        retained = self._retained_entries(diff["head_sha"], scope, current_bindings, binding_required)
        files, details = [], {}
        for changed in current_diff:
            if changed.new_path is None or changed.binary or not changed.changed_new_lines:
                continue
            path = changed.new_path
            lines = []
            try:
                current = self._source(diff['head_sha'],path)
                current_lines = current.splitlines()
                non_instrumented = is_non_instrumented_file(path)
                role_fact = self.classifier.file_fact(path, current) if self.classifier is not None else None
                excluded = (self.classifier.excluded_lines(path, current) if self.classifier is not None else
                            non_executable_lines(path, current))
                decisions = [] if non_instrumented and self.classifier is None else [
                    self._file_evidence(path, current, entry) for entry in (*prepared, *retained)]
                for mapped in decisions:
                    if mapped is not None and "coverage" in mapped:
                        coverage, old_path = mapped["coverage"], mapped["path"]
                        wanted = {mapped["mapping"][number] for number in changed.changed_new_lines
                                  if number not in excluded and number in mapped["mapping"]}
                        mapped["effective_counts"] = effective_line_counts(
                            coverage.segments_by_path.get(old_path), mapped["old"], wanted)
                for number in changed.changed_new_lines:
                    if not 0 < number <= len(current_lines):
                        self.retryable = True
                        lines.append(dict(new_line_number=number, state="unknown", coverage_source="none",
                                          regions=[], reason="current_line_out_of_range"))
                        continue
                    options = self._line_options(number, decisions)
                    exclusion = "non_instrumented_file_type" if non_instrumented else excluded.get(number)
                    if (exclusion and (self.classifier is not None or PurePosixPath(path).suffix in JVM_SUFFIXES) and
                            any(confirmed_fact(option) in ("covered", "partial", "measured") for option in options)):
                        exclusion = None
                    decision = decide_line(options, exclusion)
                    if role_fact is not None and exclusion and decision['state'] == 'not_measurable':
                        decision['proof_kind'] = role_fact['proof_kind']
                    if self.line_state is not None and not exclusion:
                        for mapped, option in zip(decisions, options):
                            self._record_fact(number, mapped, option)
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
                "details": details, "retryable": self.retryable or bool(self.line_state and self.line_state.retryable)}

    def _retained_entries(self, target_sha, scope, current_bindings, binding_required):
        """Prepares each source anchor once and reuses the ordinary Git mapper."""
        entries = {}
        if self.line_state is None:
            return []
        for anchor, rows in self.line_state.load().items():
            sha, path, digest, fact_scope, root, module = anchor
            if fact_scope != scope:
                continue
            try:
                if sha not in entries:
                    entries[sha] = dict(build={"git_sha": sha}, target_sha=target_sha, diff=self._diff(sha, target_sha),
                                        retained={}, current_bindings=current_bindings, binding_required=binding_required)
                entries[sha]["retained"].setdefault(path, []).append((digest, root, module, rows))
            except LOCAL_ERRORS:
                self.retryable = True
        for sha, entry in entries.items():
            entry["source"] = lambda path, sha=sha: self._source(sha, path)
        return list(entries.values())

    def _record_fact(self, number, mapped, option):
        fact = option.get("compact_fact", confirmed_fact(option))
        if not fact or mapped is None or "retained" in mapped:
            return
        historical = mapped["mapping"].get(number)
        if historical is None:
            return
        path = mapped["path"]
        binding = mapped.get("source_bindings", {}).get(path)
        scope = mapped.get("scope", "")
        if self.line_state.identity["engine"] == "jacoco" and (not scope or not binding):
            return
        owner = (binding["source_root_id"], binding["module_id"]) if binding else ("", "")
        anchor = (mapped["build"]["git_sha"], path, mapped["digest"], scope, *owner)
        self.line_state.record(anchor, historical, fact)

    def _diff(self, old_sha, new_sha):
        """Share each fixed-object diff across raw, formal and retained evidence."""

        key = old_sha, new_sha
        if key not in self._fixed_diffs:
            self._fixed_diffs[key] = fixed_diff(self.repository, old_sha, new_sha)
        return self._fixed_diffs[key]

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
            if "retained" in entry and historical_path not in entry["retained"]:
                return None
            old = entry["source"](historical_path)
            mapping = build_file_line_mapping(path, old, current, change)
            valid, ambiguous = verified_line_mapping(old, current, mapping.current_to_historical_lines)
            mapped = {**entry, "path": historical_path, "current_path": path, "exact_source": old == current,
                      "old": old.splitlines(), "mapping": valid, "ambiguous": ambiguous}
            if self.line_state is not None:
                mapped["digest"] = self._compact_digest(old)
            if "retained" in entry:
                expected = entry["current_bindings"].get(path)
                rows = {}
                for digest, root, module, facts in entry["retained"][historical_path]:
                    if digest != mapped["digest"]:
                        self.retryable = True
                        continue
                    if ((expected is None and entry["binding_required"]) or
                            (expected is not None and expected != dict(source_root_id=root, module_id=module))):
                        continue
                    for number, fact in facts:
                        if fact == "excluded" and root and (entry["build"]["git_sha"] != entry["target_sha"]
                                or expected is None):
                            continue
                        if number > len(mapped["old"]):
                            self.retryable = True
                            continue
                        rows.setdefault(number, set()).add(fact)
                mapped["retained_rows"] = rows
            return mapped
        except LOCAL_ERRORS:
            self.retryable = True
            return None

    def _line_options(self, number, decisions):
        """Resolve raw counts first so old region decisions cannot vote twice."""
        options = [self._line_evidence(number, entry) for entry in decisions]
        zero_inputs = set()
        zero_anchors = set()
        for entry, option in zip(decisions, options):
            if option.get("effective_zero"):
                zero_inputs.add((entry["build"]["id"], entry["item"]["input_set_sha256"]))
                zero_anchors.add((entry["build"]["git_sha"], entry["path"], entry["mapping"][number]))
        if not zero_inputs:
            return options
        for index, (entry, option) in enumerate(zip(decisions, options)):
            regions = option.get("formal_regions")
            if regions is None or not any(self._formal_hit_replaced(region, zero_inputs) for region in regions):
                continue
            has_hit = any((region["covered"] or (region.get("count") or 0) > 0)
                          and not self._formal_hit_replaced(region, zero_inputs) for region in regions)
            options[index] = dict(state="uncovered", mark_measured=True, partial_hit=has_hit)
            if not has_hit:
                # Older readers could retain the formal partial at its selected
                # Build coordinate, even when its hits came from another Build.
                anchor = entry["build"]["git_sha"], entry["path"], entry["mapping"][number]
                options[index]["compact_fact"] = None if anchor in zero_anchors else "llvm_zero"
                zero_anchors.add(anchor)
        for index, (entry, option) in enumerate(zip(decisions, options)):
            if option.get("legacy_partial") and (
                    entry["build"]["git_sha"], entry["path"], entry["mapping"][number]) in zero_anchors:
                options[index] = {"state": "uncovered", "measured": True}
        return options

    @staticmethod
    def _formal_hit_replaced(region, zero_inputs):
        source = region.get("source") or {}
        return (source.get("build_id"), source.get("input_set_sha256")) in zero_inputs

    def _line_evidence(self, number, entry):
        """Requires a complete same-Build line hit; edits never inherit an old gray state."""

        if entry is None or number in entry.get("ambiguous", ()):
            return {"state": "unknown"}
        if entry.get("new") or number not in entry["mapping"]:
            return {"state": "uncovered"}
        path = entry["path"]
        if "retained_rows" in entry:
            facts = entry["retained_rows"].get(entry["mapping"][number], ())
            if "covered" in facts:
                return dict(state="covered", coverage_source="historical_inheritance")
            if "llvm_partial" in facts:
                return dict(state="uncovered", partial_hit=True)
            if "llvm_zero" in facts:
                return dict(state="uncovered", measured=True)
            if "partial" in facts or "measured" in facts:
                return dict(state="uncovered", partial_hit="partial" in facts, measured="measured" in facts,
                            legacy_partial="partial" in facts)
            if "excluded" in facts:
                return dict(state="not_measurable")
            return dict(state="uncovered")
        if 'android' in entry:
            expected = entry.get('current_bindings',{}).get(entry.get('current_path',path))
            actual = entry.get('source_bindings',{}).get(path)
            if (expected is None and entry.get('binding_required')) or (expected is not None and actual != expected):
                return {'state':'unknown'}
            line = entry['android'].get((path,entry['mapping'][number]))
            if line is None or line['covered'] + line['missed'] == 0:
                reason = entry.get('compiled_exclusions',{}).get((path,entry['mapping'][number]))
                if reason and entry.get('current_build') and entry.get('exact_source') and expected is not None and actual == expected:
                    return dict(state='not_measurable', reason=reason, retain_exclusion=True)
                return {'state':'unknown'}
            if line['covered'] <= 0 or line['missed'] != 0 or line['state'] != 'covered':
                return {'state':'uncovered','measured':True,
                        'partial_hit': line['covered'] > 0}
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
                return dict(state='not_measurable', reason=reason, retain_exclusion=True)
            if line and line.get("source_text") != entry["old"][entry["mapping"][number] - 1]:
                self.retryable = True
                return {"state": "unknown"}
            if line and line.get('coverage_engine') == 'jacoco':
                expected = entry.get("current_bindings", {}).get(entry["current_path"])
                if (expected is None and entry.get("binding_required")) or (expected is not None and binding != expected):
                    return {"state": "unknown"}
                raw = line.get('instruction_evidence') or {}
                if line['state'] == 'covered' and raw.get('covered',0) > 0 and raw.get('missed') == 0 and entry.get('evidence_identity'):
                    return dict(state='covered',coverage_source='historical_inheritance',evidence=dict(
                        build_id=entry['build']['id'],git_sha=entry['build']['git_sha'],
                        **entry['evidence_identity']))
                measured, partial_hit = observed_line_evidence(line)
                return {'state':'uncovered','measured':measured,'partial_hit':partial_hit}
            if line and line["state"] == "covered" and line["regions"] and all(region["covered"] for region in line["regions"]):
                source = line["coverage_source"]
                if source == "current_build" and entry["build"]["git_sha"] != entry["target_sha"]:
                    source = "historical_inheritance"
                return {"state": "covered", "coverage_source": source, "regions": line["regions"],
                        "formal_regions": line["regions"]}
            if line and entry["exact_formal"] and line["state"] == "not_measurable":
                return dict(state="not_measurable", reason=line.get("reason"), retain_exclusion=True)
            if line and line["state"] == "uncovered":
                measured, partial_hit = observed_line_evidence(line)
                return {"state": "uncovered", "mark_measured": measured, "partial_hit": partial_hit,
                        **({"formal_regions": line["regions"]} if partial_hit else {})}
            return {"state": "uncovered"}
        coverage = entry["coverage"]
        if path in coverage.conflicted_paths:
            return {"state": "unknown"}
        related, error = regions_for_source_line(coverage.regions_by_path.get(path, ()),
                                                entry["mapping"][number], entry["old"])
        if error:
            return {"state": "unknown"}
        if not related:
            # The validated LLVM export and unchanged Build coordinate already
            # prove this line had no instrumentation, including whole files.
            return {"state": "not_measurable", "retain_exclusion": True}
        has_miss = any(region.count == 0 for region in related)
        if has_miss:
            has_hit = any(region.count > 0 for region in related)
            effective_hit, effective_miss = entry.get("effective_counts", {}).get(
                entry["mapping"][number], (False, False))
            if effective_miss and not effective_hit:
                return {"state": "uncovered", "measured": True, "effective_zero": True,
                        **({"compact_fact": "llvm_zero"} if has_hit else {})}
            if effective_hit:
                return {"state": "uncovered", "measured": True, "partial_hit": True,
                        "compact_fact": "llvm_partial"}
            return {"state": "uncovered", "measured": True, "partial_hit": has_hit}
        source = "current_build" if entry.get("current_build") else "historical_inheritance"
        return {"state": "covered", "coverage_source": source,
                "evidence": {"build_id": entry["build"]["id"], "git_sha": entry["build"]["git_sha"],
                             "input_set_sha256": entry["item"]["input_set_sha256"],
                             "export_sha256": entry["item"]["export_sha256"],
                             **({"reported_at": entry["item"]["updated_at"]} if entry["item"].get("updated_at") else {})}}
