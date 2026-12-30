"""Same-Build Android analysis, fixed diff and immutable production report publication."""

from ioscoverage.memory.events import span, fact, observed
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

from ioscoverage.analysis.command_runner import EvidenceCommandRunner
from ioscoverage.lifecycle.analysis_diagnostics import workspace
from ioscoverage.analysis.diff.git_diff_parser import parse_name_status_z,parse_unified_zero_patch
from ioscoverage.storage.android_bundle import read_archive,validate_bundle
from ioscoverage.storage.android_contract import run_matches_build
from ioscoverage.storage.android_independent_contract import (FORMAT as INDEPENDENT_FORMAT,
    TRIMMED_INTERMEDIATE_STORAGE,MERGED_EXEC,CONSUMED_OUTPUTS,validate_outputs,validate_snapshots)
from . import toolchain
from .lines import normalize
from .build_sources import FORMAT as SOURCE_PROJECTION_FORMAT, publish_sources
from .source_classification import classify,verified_lines
from .structure_storage import compress,FORMAT
from .publication import encoded,identity,file_identity,write,publish,reference,sync_result
from ioscoverage.analysis.mapping.source_non_executable import non_executable_lines
from ioscoverage.analysis.mapping.file_classification import is_non_instrumented_file


# A compatible writer rollback sets this to None and keeps both readers.
SOURCE_PROJECTION = SOURCE_PROJECTION_FORMAT
INTERMEDIATE_POLICY = TRIMMED_INTERMEDIATE_STORAGE


class AndroidCycleAnalyzer:
    """One immutable snapshot owner; independent exec analysis and compiler-proven history."""

    def __init__(self,configuration):
        self.configuration = configuration
        self.root = configuration.analysis_root.parent

    def analyze(self,snapshot):
        """Analyze every Build separately before deriving the current formal report."""
        from ioscoverage.analysis.orchestrator import CycleAnalysisOrchestrationError
        from .publication import file_identity
        try:
            toolchain.load(self.configuration.database_path.parent.parent)
        except (OSError,ValueError,KeyError):
            raise CycleAnalysisOrchestrationError('engine_dispatch','android_analysis_not_available','Android helper installation is unavailable or invalid')
        cycle = snapshot['cycle']
        if any((b['platform'],b['coverage_engine']) != ('android','jacoco') for b in snapshot['builds']):
            raise CycleAnalysisOrchestrationError('engine_dispatch','unsupported_coverage_engine','Mixed Build engines')
        current = [b for b in snapshot['builds'] if b['artifact_state'] == 'ready' and b['git_sha'] == cycle['head_sha']]
        selected = max(current,key=lambda b:(b['created_at'],b['id'])) if current else None
        entries = []
        for build in sorted(snapshot['builds'],key=lambda b:(b['created_at'],b['id'])):
            if build['artifact_state'] != 'ready' or not any(r['build_id'] == build['id'] and r['state'] == 'uploaded'
                    and r['analyzable'] and not r['error_message'] for r in snapshot['runs']):
                continue
            with span('android_independent'):
                result = self._analyze({**snapshot,'cycle':{**cycle,'head_sha':build['git_sha']},'builds':[build]},independent=True)
            directory = result.output_directory
            inputs = json.loads((directory/'inputs.json').read_bytes())
            entries.append(dict(directory=directory,build_id=build['id'],git_sha=build['git_sha'],
                                input_sha=result.orchestration_input_sha256,
                                completion_sha=file_identity(directory/'complete.json')['sha256'],
                                manifest=json.loads(build['manifest_json'])))
        if selected is None:
            raise CycleAnalysisOrchestrationError('input_readiness','current_build_not_found','No ready current Android Build')
        if not any(r['build_id'] == selected['id'] and r['cycle_id'] == cycle['id'] and
                   r['state'] == 'uploaded' and r['analyzable'] and not r['error_message']
                   for r in snapshot['runs']):
            raise CycleAnalysisOrchestrationError('input_readiness','current_build_has_no_analyzable_runs',
                                                 'Current Android Build has no uploaded Runs')
        manifest = json.loads(selected['manifest_json'])
        history = [e for e in entries if e['build_id'] != selected['id'] and all(e['manifest'][k] == manifest[k]
                   for k in ('variant','application_id','process_scope','scope_policy','jacoco_version'))]
        fact(history_build_count=len(history))
        with span('android_formal'):
            return self._analyze(snapshot,historical=history)

    @observed("android_python_unclassified")
    def _analyze(self,snapshot,historical=(),independent=False):
        """Derive one immutable result, encoding structures only after proof calculation."""
        from ioscoverage.analysis.orchestrator import CycleAnalysisOrchestrationError,CycleAnalysisOrchestrationResult
        cycle = snapshot["cycle"]
        try:
            java,home,engine = toolchain.load(self.configuration.database_path.parent.parent)
        except (OSError,ValueError,KeyError):
            raise CycleAnalysisOrchestrationError("engine_dispatch","android_analysis_not_available","Android helper installation is unavailable or invalid")
        fact(tool_fingerprint=identity(engine))
        candidates = [b for b in snapshot["builds"] if b["artifact_state"] == "ready" and b["git_sha"] == cycle["head_sha"]]
        if not candidates:
            raise CycleAnalysisOrchestrationError("build_selection","current_build_not_found","No ready current Android Build")
        if any((b["platform"],b["coverage_engine"]) != ("android","jacoco") for b in snapshot["builds"]):
            raise CycleAnalysisOrchestrationError("engine_dispatch","unsupported_coverage_engine","Cycle has mixed or unsupported Build engines")
        build = max(candidates,key=lambda b:(b["created_at"],b["id"]))
        runs = [r for r in snapshot["runs"] if r["build_id"] == build["id"] and r["cycle_id"] == cycle["id"]
                and r["state"] == "uploaded" and r["analyzable"] and not r["error_message"]]
        if not runs:
            raise CycleAnalysisOrchestrationError("build_selection","current_build_has_no_analyzable_runs","Current Android Build has no uploaded Runs")
        staging = None
        runner = None
        try:
            manifest = json.loads(build["manifest_json"])
            if identity(manifest) != build["manifest_sha256"] or manifest["build_id"] != build["id"] or manifest["cycle_id"] != cycle["id"]:
                raise ValueError("Build manifest identity differs")
            base = self.configuration.data_dir / "cycles" / cycle["id"]
            build_dir = base / "builds" / build["id"]
            self._exact_json(build_dir / "manifest.json",manifest)
            artifacts = {role:build_dir / "artifacts" / descriptor["filename"] for role,descriptor in manifest["artifacts"].items()}
            for role,path in artifacts.items():
                if file_identity(path) != {k:manifest["artifacts"][role][k] for k in ("size","sha256")}:
                    raise ValueError("registered artifact bytes differ")
            repository = self.configuration.project_repository(cycle["project"])
            validate_bundle(artifacts,manifest,repository,2*1024**3)
            bundle = read_archive(artifacts["analysis_bundle"],2*1024**3)
            from ioscoverage.storage.android_measurability import build_context
            from .measurability import Classifier
            registry = getattr(self.configuration,'project_registry',None)
            rules = registry.require(cycle['project']).coverage_classification if registry is not None else ()
            scope_context, scope_reference = build_context(self.root, cycle['id'], build['id'],
                rules, project=cycle['project'], git_sha=manifest['git_sha'],
                variant=manifest['variant'], manifest_sha256=build['manifest_sha256'])
            classifier = Classifier(scope_context)
            run_inputs,profiles = [],[]
            for run in sorted(runs,key=lambda r:r["id"]):
                metadata = json.loads(run["metadata_json"])
                if identity(metadata) != run["metadata_sha256"] or not run_matches_build(metadata,manifest):
                    raise ValueError("Run metadata differs from Build")
                directory = base / "runs" / run["id"]
                self._exact_json(directory / "metadata.json",metadata)
                payload = directory / "payload.exec"
                if file_identity(payload) != dict(size=run["payload_size"],sha256=run["payload_sha256"]):
                    raise ValueError("Run payload changed")
                profiles.append(str(payload))
                run_inputs.append({k:run[k] for k in ("id","build_id","cycle_id","metadata_sha256","payload_size","payload_sha256")})
            from .inputs import independent_inputs
            inputs = independent_inputs(engine=engine,cycle=cycle,manifest=manifest,
                manifest_sha256=build['manifest_sha256'],runs=run_inputs,measurability=scope_reference)
            inputs['independent'] = independent
            from ioscoverage.storage import android_raw
            inputs['intermediate_storage'] = INTERMEDIATE_POLICY
            inputs['historical_evidence'] = [{k:e[k] for k in ('build_id','git_sha','input_sha','completion_sha')} for e in historical]
            from ioscoverage.storage.reports import CoverageReportStore
            from ioscoverage.storage.android_formal_contract import (DELTA_FORMAT as FORMAL_FORMAT,
                resolve,is_fixed_output,validate_outputs as validate_formal_outputs,validate_evidence,validate_history)
            store = CoverageReportStore(self.root,None)
            raw = None
            if not independent:
                raw_inputs = dict(inputs,independent=True,historical_evidence=[])
                raw_sha = identity(raw_inputs)
                raw_directory = self.root/'android-build'/cycle['id']/build['id']/raw_sha
                raw_complete = store._load_json(raw_directory/'complete.json')
                inputs.update(formal_format=FORMAL_FORMAT,current_raw=dict(build_id=build['id'],
                    input_set_sha256=raw_sha,completion=file_identity(raw_directory/'complete.json'),
                    export=raw_complete['outputs']['line-evidence.json']))
                if SOURCE_PROJECTION is not None:
                    inputs['source_projection'] = SOURCE_PROJECTION
                raw = resolve(store,inputs)
            result_sha = identity(inputs)
            fact(input_fingerprint=result_sha)
            final_cycle = (self.root / 'android-build' / cycle['id'] / build['id'] / result_sha if independent else
                           self.root / "cycle-coverage" / cycle["id"] / build["id"] / result_sha)
            final_orchestration = self.root / "cycle-latest" / cycle["id"] / result_sha
            if independent and final_cycle.exists():
                from ioscoverage.storage.reports import CoverageReportStore
                complete = CoverageReportStore(self.root,None)._validate_result_directory(final_cycle,"complete.json","cycle_input_set_sha256",result_sha)
                validate_outputs(inputs,complete['outputs'])
                from ioscoverage.storage.android_fixed_contract import resolve as resolve_fixed
                fixed = resolve_fixed(store,final_cycle,inputs,complete['outputs'])
                from ioscoverage.storage.android_measurability import validate_result
                validate_result(store,final_cycle,inputs,store._load_json(fixed['directory']/'source-index.json'))
                validate_snapshots(store._load_json(fixed['directory']/'source-index.json'),fixed['outputs'])
                sync_result(fixed['directory'])
                if json.loads((final_cycle/'inputs.json').read_bytes()) != inputs:
                    raise ValueError('published Android independent input identity differs')
                android_raw.load(final_cycle/'line-evidence.json',inputs,expected=complete['outputs']['line-evidence.json'])
                sync_result(final_cycle)
                return CycleAnalysisOrchestrationResult(result_sha,final_cycle,json.loads((final_cycle/'summary.json').read_bytes()),True)
            if not independent and final_orchestration.exists():
                store._validate_result_directory(final_orchestration,"complete.json","orchestration_input_sha256",result_sha)
                complete = store._validate_result_directory(final_cycle,"complete.json","cycle_input_set_sha256",result_sha)
                if store._load_json(final_cycle / "inputs.json") != inputs:
                    raise ValueError("published Android input identity differs")
                # Both trees can be valid on their own but disagree at the report pointer.
                results = store._load_json(final_orchestration / "results.json")
                from ioscoverage.storage.analysis_paths import result_path_matches
                actual_reference = results.get("cycle_coverage_result")
                expected_reference = reference(final_cycle,"cycle_input_set_sha256",result_sha)
                if (not isinstance(actual_reference, dict)
                        or not result_path_matches(self.root, actual_reference.get("output_directory"), final_cycle)
                        or {k:v for k,v in actual_reference.items() if k != "output_directory"}
                        != {k:v for k,v in expected_reference.items() if k != "output_directory"}):
                    raise ValueError("published Android Cycle result reference differs")
                summary = store._load_orchestration_summary(final_orchestration)
                if (summary.get("cycle_input_set_sha256") != result_sha
                        or summary.get("current_build_id") != build["id"]):
                    raise ValueError("published Android orchestration report identity differs")
                validate_formal_outputs(inputs,complete['outputs'])
                validate_evidence(store,final_cycle,inputs,raw=raw)
                validate_history(store,inputs)
                # A prior publish may have renamed before ancestor fsync failed.
                # Re-establish both validated results' durability before success.
                sync_result(final_cycle)
                sync_result(final_orchestration)
                return CycleAnalysisOrchestrationResult(result_sha,final_orchestration,summary,True)
            staging = Path(tempfile.mkdtemp(prefix="android-",dir=self._staging_root(cycle["id"])))
            if final_cycle.exists():
                from ioscoverage.storage.reports import CoverageReportStore
                complete = store._validate_result_directory(final_cycle,"complete.json","cycle_input_set_sha256",result_sha)
                validate_formal_outputs(inputs,complete['outputs'])
                if json.loads((final_cycle / "inputs.json").read_bytes()) != inputs:
                    raise ValueError("published Android input identity differs")
                validate_evidence(store,final_cycle,inputs,raw=raw)
                validate_history(store,inputs)
                summary = json.loads((final_cycle / "summary.json").read_bytes())
                return self._finish(staging,final_cycle,final_orchestration,summary,result_sha)
            if independent:
                from .fixed_storage import lookup
                external_graph = lookup(store,inputs)
                originals = staging / "originals"
                originals.mkdir()
                class_index = json.loads(bundle["class-index.json"])["classes"]
                for item in class_index:
                    # Archive validation already proved each internal class identity.
                    path = originals / (hashlib.sha256(item["name"].encode()).hexdigest() + ".class")
                    path.parent.mkdir(parents=True,exist_ok=True)
                    path.write_bytes(bundle[item["archive_path"]])
                chain = json.loads(bundle["build-chain.json"])
                selection = staging / 'analysis-classes.txt'
                selection.write_text('\n'.join(sorted(c['name'] for c in class_index
                    if c['source_status'] in ('bound','inline/no_source') and c['name'] not in chain['instrumentation_exclusions']))+'\n')
                runner = EvidenceCommandRunner(staging,self.configuration.developer_dir)
                completed = runner.run("jacoco",[str(java),"-Xmx512m","-XX:ActiveProcessorCount=2","-cp",str(home / "lib/*"),
                    "platform.coverage.SameBuildReport",str(originals),str(staging / "engine"),'--analysis-classes',str(selection),
                    *(['--skip-method-structure'] if external_graph is not None else []),*profiles],timeout_seconds=120)
                if completed.returncode != 0:
                    raise CycleAnalysisOrchestrationError("android_helper","android_helper_failed","JaCoCo helper failed or timed out")
                evidence = normalize(bundle,(staging / "engine/method-lines.tsv").read_text(),
                                     (staging / "engine/class-metadata.tsv").read_text(),chain["instrumentation_exclusions"])
                classification = classify(bundle,staging/'engine',evidence,chain['instrumentation_exclusions'],
                    structure_path=external_graph['directory']/'engine/method-structure.tsv' if external_graph is not None else None)
                write(staging/'source-classification.json',classification)
                exclusions = verified_lines(classification,json.loads(bundle['source-index.json']))
                shutil.rmtree(originals)
                write(staging / "inputs.json",inputs)
                write(staging / 'measurability.json', scope_context)
                android_raw.write(staging / "line-evidence.json",inputs,dict(schema_version=1,coverage_engine="jacoco",lines=evidence,
                    instrumentation_exclusions=chain["instrumentation_exclusions"],external_classes=[c["name"] for c in class_index if c["source_status"] != "bound"]))
                if external_graph is None:
                    from .fixed_storage import BUNDLE_INDEX_ROLES
                    for name in BUNDLE_INDEX_ROLES:
                        write(staging / name,json.loads(bundle[name]))
                    from .history import publish_snapshots
                    publish_snapshots(staging,bundle)
            else:
                # Only invocation-local duties are copied. Fixed roles resolve
                # through the exact verified current raw, never a latest pointer.
                for name in raw['completion']['outputs']:
                    if name in ('inputs.json','summary.json','commands.json','line-evidence.json','fixed-reference.json') or is_fixed_output(name):
                        continue
                    target = staging/name
                    target.parent.mkdir(parents=True,exist_ok=True)
                    shutil.copyfile(raw['directory']/name,target)
                # Canonical raw has the independent reader's capacity, not the
                # report metadata limit; resolve already verified its full bytes.
                evidence = android_raw.load(raw['directory']/'line-evidence.json',raw['inputs'],
                    expected=raw['reference']['export'])['lines']
                classification = store._load_json(staging/'source-classification.json')
                bundle = {name:(raw['fixed_directory']/name).read_bytes() for name in
                          ('source-index.json','class-index.json','build-chain.json')}
                for source in json.loads(bundle['source-index.json'])['files']:
                    bundle[source['archive_path']] = (raw['fixed_directory']/'source-snapshots'/source['sha256']).read_bytes()
                exclusions = verified_lines(classification,json.loads(bundle['source-index.json']))
                chain = json.loads(bundle['build-chain.json'])
                write(staging/'inputs.json',inputs)
                write(staging/'commands.json',[])
            summary = dict(status="complete",coverage_engine="jacoco",platform="android",cycle_id=cycle["id"],current_build_id=build["id"],
                cycle_input_set_sha256=result_sha)
            summary['variant'] = manifest['variant']
            if not independent:
                from .history import inherit
                formal_evidence = inherit(bundle,evidence,raw['fixed_directory']/'engine/method-structure.tsv',historical,
                    (raw['fixed_directory']/'engine/class-metadata.tsv').read_text(),chain['instrumentation_exclusions'],repository,manifest['git_sha']) if historical else evidence
                from ioscoverage.storage.android_formal_evidence import write as write_evidence,OUTPUT
                write_evidence(staging/OUTPUT,inputs,evidence,formal_evidence)
                lines,counts,per_file = self._diff(repository,manifest,bundle,formal_evidence,result_sha,exclusions,classifier=classifier)
                summary.update(lines=counts,per_file=per_file,
                    changed_line_coverage_percent=(100*counts['covered']/counts['measurable'] if counts['measurable'] else None),
                    build_source_files=publish_sources(staging,bundle,formal_evidence,exclusions,inputs=inputs,classifier=classifier))
                write(staging / "cumulative-line-coverage.json",dict(schema_version=1,coverage_engine="jacoco",lines=lines))
            summary['completed_at'] = datetime.now(timezone.utc).isoformat()
            write(staging / "summary.json",summary)
            if independent:
                clone_diagnostics = {}
                try:
                    if external_graph is None:
                        compress(staging/'engine/method-structure.tsv')
                    # Freeze all facts before pruning only this private invocation.
                    # Publication below fsyncs the retained set before atomic rename.
                    sync_result(staging)
                    for name in sorted(CONSUMED_OUTPUTS):
                        (staging/name).unlink()
                    from .fixed_storage import externalize
                    fixed = externalize(store,staging,inputs,external_graph=external_graph,
                                        bundle=bundle if external_graph is not None else None,
                                        clone_diagnostics=clone_diagnostics)
                finally:
                    if clone_diagnostics and runner.records:
                        runner.records[-1]['fixed_graph_clone'] = clone_diagnostics
                validate_snapshots(json.loads(bundle['source-index.json']),fixed['outputs'])
                if INTERMEDIATE_POLICY == TRIMMED_INTERMEDIATE_STORAGE:
                    merged = staging/MERGED_EXEC
                    # Bind an exact reconstruction target before removing the private copy.
                    runner.records[-1]['merged_exec'] = file_identity(merged)
                write(staging/'commands.json',runner.records)
                if INTERMEDIATE_POLICY == TRIMMED_INTERMEDIATE_STORAGE:
                    merged.unlink()
                outputs = {p.relative_to(staging).as_posix():None for p in staging.rglob('*') if p.is_file()}
                validate_outputs(inputs,outputs)
            else:
                # Recheck the persistent dependency at the publication boundary.
                raw = resolve(store,inputs)
                validate_evidence(store,staging,inputs,raw=raw)
                validate_history(store,inputs)
                validate_formal_outputs(inputs,{p.relative_to(staging).as_posix():None
                    for p in staging.rglob('*') if p.is_file()})
            publish(staging, final_cycle, "cycle_input_set_sha256", result_sha,
                    evidence_database=self.configuration.database_path if independent else None)
            if independent:
                return CycleAnalysisOrchestrationResult(result_sha,final_cycle,summary,False)
            staging = Path(tempfile.mkdtemp(prefix="android-orchestration-",dir=self._staging_root(cycle["id"])))
            return self._finish(staging,final_cycle,final_orchestration,summary,result_sha)
        except CycleAnalysisOrchestrationError:
            raise
        except Exception as error:
            raise CycleAnalysisOrchestrationError("android_analysis","android_input_or_mapping_invalid","Android immutable input, source mapping or publication failed") from error
        finally:
            # Retain unpublished failure evidence and every original input.
            if staging is not None and staging.exists():
                if not any(staging.iterdir()):
                    staging.rmdir()
                else:
                    self._retain_failed_staging(staging,runner)

    def _retain_failed_staging(self,staging,runner):
        """Preserve an unpublished attempt with files and any available command records."""
        commands = staging/'commands.json'
        if runner is not None and runner.records and not commands.exists():
            try:
                write(commands,runner.records)
            except OSError:
                # Retain the available files and preserve the analysis error.
                pass
        if self.configuration.android_attempt_id is not None:
            return  # The parent archives the scoped attempt after the group exits.
        failure = self.root / ".failed"
        failure.mkdir(exist_ok=True)
        staging.rename(failure / staging.name)

    @observed("android_publication")
    def _finish(self,staging,cycle_directory,orchestration_directory,summary,result_sha):
        """Complete a verified Cycle publication, including post-rename crash recovery."""
        from ioscoverage.analysis.orchestrator import CycleAnalysisOrchestrationResult
        inputs = json.loads((cycle_directory / "inputs.json").read_bytes())
        if 'formal_format' in inputs or 'current_raw' in inputs:
            from ioscoverage.storage.android_formal_contract import resolve,validate_evidence,validate_history,validate_outputs
            from ioscoverage.storage.reports import CoverageReportStore
            store = CoverageReportStore(self.root,None)
            if 'source_projection' in inputs:
                complete = store._validate_result_directory(cycle_directory,"complete.json","cycle_input_set_sha256",result_sha)
                if identity(inputs) != result_sha:
                    raise ValueError('Android source projection input differs from completion')
                validate_outputs(inputs,complete['outputs'])
            raw = resolve(store,inputs)
            validate_evidence(store,cycle_directory,inputs,raw=raw)
            validate_history(store,inputs)
            sync_result(cycle_directory)
        orchestration = dict(status="complete",coverage_engine="jacoco",current_build_id=summary["current_build_id"],cycle_id=summary["cycle_id"],
            orchestration_input_sha256=result_sha,cycle_input_set_sha256=result_sha,cumulative_summary=summary,completed_at=summary["completed_at"])
        write(staging / "manifest.json",dict(coverage_engine="jacoco",inputs=inputs))
        write(staging / "summary.json",orchestration)
        write(staging / "results.json",dict(single_build_results=[],current_diff_result=None,
            cycle_coverage_result=reference(cycle_directory,"cycle_input_set_sha256",result_sha)))
        publish(staging,orchestration_directory,"orchestration_input_sha256",result_sha)
        return CycleAnalysisOrchestrationResult(result_sha,orchestration_directory,orchestration,False)

    def _staging_root(self, cycle_id):
        """Scopes actual writes to the worker attempt when running under the server."""
        root = self.root / ".staging"
        if self.configuration.android_attempt_id is not None:
            root = workspace(self.root, cycle_id, self.configuration.android_attempt_id) / "attachments"
        root.mkdir(parents=True,exist_ok=True)
        return root

    def _exact_json(self,path,document):
        if path.is_symlink() or path.read_bytes() != encoded(document)+b"\n":
            raise ValueError("stored JSON bytes differ")

    def _diff(self,repository,manifest,bundle,evidence,input_sha,compiled_exclusions=None,*,classifier=None):
        from .measurability import Classifier
        classifier = classifier if classifier is not None else Classifier()
        status,patch = repository.diff_text(manifest["merge_base_sha"],manifest["git_sha"])
        files = parse_unified_zero_patch(patch,parse_name_status_z(status))
        sources = json.loads(bundle["source-index.json"])
        main_roots = {r["source_root_id"] for r in sources["roots"] if r["kind"] == "main"}
        compiled, compiled_by_file = {}, {}
        for (root,path,number),reason in (compiled_exclusions or {}).items():
            if root in main_roots:
                if (path,number) in compiled:
                    raise ValueError('ambiguous main source classification')
                compiled[path,number] = reason
                compiled_by_file.setdefault(path, {})[number] = reason
        main, measured_by_file = {}, {}
        for item in evidence:
            if item["source_root_id"] in main_roots:
                key = item["path"],item["line"]
                if key in main:
                    raise ValueError("ambiguous main source evidence")
                main[key] = item
                measured_by_file.setdefault(item['path'], set()).add(item['line'])
        lines,per_file = [],[]
        total = dict(changed_new_side=0,measurable=0,covered=0,uncovered=0,not_measurable=0,unknown=0,deleted_excluded=0,covered_with_inherited_evidence=0)
        for file in files:
            counts = {key:0 for key in total}
            counts["deleted_excluded"] = file.deleted_excluded
            path = file.new_path or file.old_path
            # Gitlinks remain their one actual MR row; they never expand child source.
            gitlink = None
            if file.changed_new_lines:
                try:
                    gitlink = repository.gitlink_commit(manifest["git_sha"],path)
                except Exception:
                    pass
            source = ("Subproject commit " + gitlink if gitlink else
                repository.source_bytes(manifest['git_sha'],path).decode('utf-8') if hasattr(repository,'source_bytes') else
                repository.source(manifest['git_sha'],path)) if file.changed_new_lines else ''
            text = source.splitlines()
            # Deletion-only files have no target rows or loaded source. They
            # contribute deletion counts without making a source-SHA claim.
            excluded = classifier.excluded_lines(path,source, measured=measured_by_file.get(path, ()),
                compiled=compiled_by_file.get(path, {})) if file.changed_new_lines else {}
            file_fact = classifier.file_fact(path,source,measured=bool(measured_by_file.get(path))) if file.changed_new_lines else None
            non_instrumented = is_non_instrumented_file(path)
            for number in file.changed_new_lines:
                if not 1 <= number <= len(text):
                    raise ValueError("diff coordinate outside fixed source")
                item = main.get((path,number))
                exclusion = ('gitlink' if gitlink else 'non_instrumented_file_type' if non_instrumented else excluded.get(number) or compiled.get((path,number)))
                state = item["state"] if item else "not_measurable" if exclusion else "unknown"
                counts["changed_new_side"] += 1
                counts[state] += 1
                if item and item.get('historical_evidence'):
                    counts['covered_with_inherited_evidence'] += 1
                if state in ("covered","uncovered"):
                    counts["measurable"] += 1
                lines.append(dict(coverage_engine="jacoco",repo_relative_path=path,new_line_number=number,
                    source_text=text[number-1],source_text_sha256=hashlib.sha256(text[number-1].encode()).hexdigest(),
                    state=state,reason="compiler_proven_history" if item and item.get("historical_evidence") else "all_instructions_hit" if state == "covered" else "missed_instructions" if item else exclusion or "no_measurable_mapping",
                    regions=[],instruction_evidence=item,build_id=manifest["build_id"],input_set_sha256=input_sha,git_sha=manifest["git_sha"]))
                if state == 'not_measurable' and file_fact is not None:
                    lines[-1]['proof_kind'] = file_fact['proof_kind']
            per_file.append(dict(repo_relative_path=path,git_status=file.status,**counts))
            if file_fact is not None: per_file[-1]['classification'] = file_fact
            for key in total:
                total[key] += counts[key]
        return lines,total,per_file
