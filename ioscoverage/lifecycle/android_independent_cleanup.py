"""Explicit offline-only cleanup of proven redundant Android independent results."""

import json
import sqlite3
import time
from itertools import chain

from ioscoverage.analysis.android.publication import identity
from ioscoverage.lifecycle.analysis_diagnostics import managed_failed_inputs, unresolved_staging
from ioscoverage.lifecycle.cleanup import RuntimeCleanupError, RuntimeDataCleaner, _FixedAnalysisState
from ioscoverage.lifecycle.runtime_lock import RuntimeProcessLock, RuntimeLockError
from ioscoverage.lifecycle.secure_delete import SecureRuntimeDeletion, SecureDeletionError
from ioscoverage.storage.android_evidence import references, file_identity
from ioscoverage.storage.android_selection import metadata, selection, validate, replacement_reason
from ioscoverage.storage.android_independent_contract import required_outputs
from ioscoverage.storage.android_formal_contract import (current_inputs,resolve,
    validate_outputs as validate_formal_outputs,validate_evidence,validate_history)
from ioscoverage.storage.reports import CoverageReportStore, CoverageReportError


class AndroidIndependentCleaner:
    """Own one writer-free snapshot; never join automatic/online LLVM cleanup.

    Stopping the service also drains HTTP readers and in-memory presentations.
    A plan is an audit artifact, not a publication or a substitute for revalidation.
    All formal results (including uncommitted recovery results) are protected.
    """

    def __init__(self, paths):
        """Reuse existing read-only snapshot, tree identity and deletion boundaries."""
        self.paths = paths
        self.audit = RuntimeDataCleaner(paths)

    def run(self, apply=False, expected_plan=None):
        """Plan read-only; apply only an exactly reviewed plan under the runtime lock."""
        if apply and expected_plan is None:
            raise RuntimeCleanupError('reviewed_plan_required','Android cleanup requires a reviewed exact plan')
        try:
            if not apply:
                return self._plan()
            with RuntimeProcessLock(self.paths.server_lock):
                plan = self._plan()
                if plan != expected_plan:
                    raise RuntimeCleanupError('android_plan_changed','Android cleanup plan or dependencies changed')
                if not plan['candidates']:
                    return dict(plan,dry_run=False,released_bytes=0)
                with SecureRuntimeDeletion(self.paths.root) as secure:
                    # Preflight ALL candidates and keepers before any isolation.
                    for candidate in plan['candidates']:
                        for entry in (candidate,candidate['replacement_tree']):
                            secure.verify_tree(entry['relative'],[tuple(x) for x in entry['tree']])
                    for entry in plan.get('fixed_dependencies',[]):
                        secure.verify_tree(entry['relative'],[tuple(x) for x in entry['tree']])
                    if identity(self.audit._snapshot()) != plan['snapshot_sha256']:
                        raise RuntimeCleanupError('android_snapshot_changed','Android lifecycle state changed')
                    for candidate in plan['candidates']:
                        keeper = candidate['replacement_tree']
                        secure.delete_tree(candidate['relative'],[tuple(x) for x in candidate['tree']],
                            retained_tree=(keeper['relative'],[tuple(x) for x in keeper['tree']]),
                            retained_trees=[(d['relative'],[tuple(x) for x in d['tree']])
                                for d in plan.get('fixed_dependencies',[])])
                return dict(plan,dry_run=False,released_bytes=plan['logical_bytes'])
        except RuntimeLockError as error:
            raise RuntimeCleanupError('service_running','Stop the service and drain readers before Android cleanup') from error
        except SecureDeletionError as error:
            raise RuntimeCleanupError(error.code,error.message) from error
        except (CoverageReportError,OSError,ValueError,KeyError,TypeError,sqlite3.Error) as error:
            raise RuntimeCleanupError('android_cleanup_unproven','Android dependencies or bytes could not be proven') from error

    def _tree(self, directory):
        """Bind an entire directory, including completion and unlisted empty directories."""
        tree = self.audit._directory_tree_identity(directory)
        if tree is None:
            raise ValueError('unsafe Android tree')
        return dict(relative=str(directory.relative_to(self.paths.root)),
            tree=[list(x) for x in tree],size=sum(x[2] for x in tree if x[1]=='file'))

    def _bind_inputs(self, item, builds, runs):
        """Retain and verify exact original Build/Run bytes, without LLVM baselines."""
        inputs = item['inputs']
        build = builds[inputs['build_id']]
        manifest = json.loads(build['manifest_json'])
        base = self.paths.data_dir/'cycles'/inputs['cycle_id']
        build_dir = base/'builds'/build['id']
        if ((build['platform'],build['coverage_engine'],build['artifact_state']) != ('android','jacoco','ready')
                or build['cycle_id'] != inputs['cycle_id'] or identity(manifest) != inputs['manifest_sha256']
                or build['manifest_sha256'] != inputs['manifest_sha256']
                or json.loads((build_dir/'manifest.json').read_bytes()) != manifest):
            raise ValueError('Android Build changed')
        for key in ('git_sha','merge_base_sha','target_sha_at_build'):
            if inputs[key] != manifest[key]:
                raise ValueError('Android fixed Git identity changed')
        for desc in manifest['artifacts'].values():
            path = build_dir/'artifacts'/self.audit._safe_relative(desc['filename'])
            if file_identity(path) != {k:desc[k] for k in ('size','sha256')}:
                raise ValueError('Android original artifact changed')
        from ioscoverage.storage.android_contract import run_matches_build
        for old in inputs['runs']:
            run = runs[old['id']]
            if (any(run[k] != v for k,v in old.items()) or run['state'] != 'uploaded'
                    or not run['analyzable'] or run['error_message']):
                raise ValueError('Android Run changed')
            directory = base/'runs'/run['id']
            meta = json.loads((directory/'metadata.json').read_bytes())
            if (identity(meta) != old['metadata_sha256'] or not run_matches_build(meta,manifest)
                    or file_identity(directory/'payload.exec') != dict(size=old['payload_size'],sha256=old['payload_sha256'])
                    or (directory/'upload.sha256').read_text().strip() != old['payload_sha256']):
                raise ValueError('Android original Run changed')

    def _formal_dependencies(self, cycle_id, known, fixed_dependencies, retiring_paths=frozenset(), released_build_ids=frozenset(), retiring_orchestrations=frozenset()):
        """Protect every retained formal/history/recovery input and exact completion SHA.

        Protecting all surviving formal results is deliberately stronger than the
        current/previous success requirement; this task never retires formal data.
        An incomplete result blocks the Cycle rather than guessing its dependencies.
        """
        protected, markers = {}, []
        store = CoverageReportStore(self.paths.analysis_dir,None)
        for directory in sorted((self.paths.analysis_dir/'cycle-coverage'/cycle_id).glob('*/*')):
            if directory in retiring_paths and directory.parent.name in released_build_ids:
                continue  # A verified final archive owns this ended formal's display duty.
            sha = directory.name
            complete = store._validate_result_directory(directory,'complete.json','cycle_input_set_sha256',sha)
            inputs = store._load_json(directory/'inputs.json')
            if (identity(inputs) != sha or inputs['cycle_id'] != cycle_id or inputs['independent'] is not False
                    or inputs['build_id'] != directory.parent.name
                    or not isinstance(inputs.get('engine'),dict)
                    or inputs['engine'].get('jacoco_version') != '0.8.16'):
                raise ValueError('unproven Android formal recovery result')
            markers.append(dict(relative=str(directory.relative_to(self.paths.root)),completion=file_identity(directory/'complete.json')))
            # New formal inputs bind raw explicitly. Strip those formal-only
            # fields before deriving identity; never hash the reference itself.
            required_outputs(inputs)
            from ioscoverage.storage.android_formal_evidence import OUTPUT as DELTA_OUTPUT
            if 'formal_format' not in inputs:
                from ioscoverage.storage.android_source_projection import validate_outputs as validate_projection_outputs
                validate_projection_outputs(inputs,complete['outputs'],supported=False)
            if DELTA_OUTPUT in complete['outputs'] and 'formal_format' not in inputs:
                raise ValueError('Android formal overlay lacks its versioned contract')
            current = identity(current_inputs(inputs))
            if 'formal_format' in inputs or 'current_raw' in inputs:
                validate_formal_outputs(inputs,complete['outputs'])
                dependency = resolve(store,inputs)
                validate_evidence(store,directory,inputs,raw=dependency)
                validate_history(store,inputs)
                if current not in known or dependency['reference']['completion'] != known[current]['reference']['completion']:
                    raise ValueError('Android formal current raw dependency not closed')
            if current in known and directory not in retiring_paths:
                protected.setdefault(current,[]).append('formal_current_or_recovery')
            for ref in inputs['historical_evidence']:
                dependency = known.get(ref['input_sha'])
                if (dependency is None or dependency['reference']['build_id'] != ref['build_id']
                        or dependency['reference']['completion']['sha256'] != ref['completion_sha']
                        or dependency['inputs']['git_sha'] != ref['git_sha']):
                    raise ValueError('Android formal history dependency not closed')
                validate(dependency,self.paths.analysis_dir)
                if directory not in retiring_paths:
                    protected.setdefault(ref['input_sha'],[]).append('formal_history_completion')
        # A published orchestration is never removed. Validate its exact formal
        # reference; this covers current/previous success and post-rename recovery.
        for directory in sorted((self.paths.analysis_dir/'cycle-latest'/cycle_id).glob('*')):
            if directory in retiring_orchestrations:
                continue
            if released_build_ids:
                summary=store._load_json(directory/'summary.json')
                if summary.get('current_build_id') in released_build_ids:
                    continue
            sha = directory.name
            store._validate_result_directory(directory,'complete.json','orchestration_input_sha256',sha)
            ref = store._load_json(directory/'results.json')['cycle_coverage_result']
            target = self.paths.analysis_dir/'cycle-coverage'/cycle_id
            matches = list(target.glob('*/'+ref['cycle_input_set_sha256']))
            from ioscoverage.storage.analysis_paths import result_path_matches
            if len(matches) != 1 or not result_path_matches(self.paths.analysis_dir, ref['output_directory'], matches[0]):
                raise ValueError('Android formal reference path differs')
            store._validate_reference(ref,matches[0])
            manifest = store._load_json(directory/'manifest.json')
            formal_inputs = store._load_json(matches[0]/'inputs.json')
            summary = store._load_json(directory/'summary.json')
            if (manifest.get('coverage_engine') != 'jacoco' or manifest.get('inputs') != formal_inputs
                    or summary.get('cycle_id') != cycle_id or summary.get('orchestration_input_sha256') != sha
                    or summary.get('current_build_id') != formal_inputs['build_id']
                    or summary.get('cycle_input_set_sha256') != ref['cycle_input_set_sha256']):
                raise ValueError('Android orchestration ownership differs')
            markers.append(dict(relative=str(directory.relative_to(self.paths.root)),completion=file_identity(directory/'complete.json')))
        # Failed attempts retain their declared proof sources for diagnosis too.
        legacy = sorted((self.paths.analysis_dir/'.failed').glob('*/inputs.json'))
        managed = managed_failed_inputs(self.paths.analysis_dir,cycle_id,time.time())
        for path in chain(legacy,managed):
            inputs = store._load_json(path)
            if inputs.get('cycle_id') != cycle_id:
                continue
            if inputs.get('build_id') in released_build_ids:
                continue  # A stopped ended-round attempt has no future recovery consumer.
            if 'fixed_storage' in inputs and inputs.get('independent') is True:
                from ioscoverage.storage.android_fixed_contract import resolve as resolve_fixed,REFERENCE
                if (path.parent/REFERENCE).exists():
                    fixed = resolve_fixed(store,path.parent,inputs,{REFERENCE:file_identity(path.parent/REFERENCE)})
                    tree = self._tree(fixed['directory'])
                    fixed_dependencies[tree['relative']] = tree
            if 'formal_format' in inputs or 'current_raw' in inputs:
                dependency = resolve(store,inputs)
                current = dependency['reference']['input_set_sha256']
                if current not in known:
                    raise ValueError('failed attempt raw dependency not closed')
                protected.setdefault(current,[]).append('failed_attempt_current_raw')
            for ref in inputs.get('historical_evidence',[]):
                dependency = known[ref['input_sha']]
                if dependency['reference']['completion']['sha256'] != ref['completion_sha']:
                    raise ValueError('failed attempt dependency changed')
                protected.setdefault(ref['input_sha'],[]).append('failed_attempt_history')
        return protected, markers

    def _plan(self):
        """Build exact candidates plus explicit per-object retention reasons, never write runtime."""
        snapshot = self.audit._snapshot()
        if self.audit._unsafe_symlinks():
            raise ValueError('unsafe runtime symlink')
        builds = {b['id']:b for b in snapshot['builds']}
        runs = {r['id']:r for r in snapshot['runs']}
        states = {s['cycle_id']:s for s in snapshot['states']}
        candidates, retained, dependencies = [], [], []
        fixed_dependencies = {}
        for cycle in snapshot['cycles']:
            cycle_id = cycle['id']
            if cycle.get('status')=='archived':
                continue
            members = [b for b in builds.values() if b['cycle_id']==cycle_id]
            if not members or any((b['platform'],b['coverage_engine']) != ('android','jacoco') for b in members):
                continue
            active_round=cycle.get('current_round')
            active_builds={b['id'] for b in members if active_round is None or b.get('round_number',1)==active_round}
            refs = references(self.paths.analysis_dir,cycle_id,**({'build_ids':active_builds} if active_round is not None else {}))
            selected = selection(self.paths.analysis_dir,cycle_id,refs)
            known = {}
            blocked = None
            protected = {}
            try:
                blocked = 'independent_identity_unproven'
                for ref in refs:
                    item = metadata(self.paths.analysis_dir,cycle_id,ref,require_contract=False)
                    known[ref['input_set_sha256']] = item
                    if 'fixed_storage' in item['inputs']:
                        tree = self._tree(item['fixed']['directory'])
                        fixed_dependencies[tree['relative']] = tree
                all_dirs = list((self.paths.analysis_dir/'android-build'/cycle_id).glob('*/*'))
                if len(all_dirs) != len(refs):
                    raise ValueError('incomplete independent recovery result')
                blocked = 'formal_dependency_unproven'
                state = states.get(cycle_id,{})
                if state.get('latest_success_generation') is not None:
                    CoverageReportStore(self.paths.analysis_dir,_FixedAnalysisState(state)).get_report(cycle_id)
                protected, markers = self._formal_dependencies(cycle_id,known,fixed_dependencies)
                dependencies.extend(markers)
                blocked = 'pending_or_running_work'
                if (any(s['status'] in ('queued','running') for s in snapshot['states'])
                        or any(b['artifact_state'] != 'ready' for b in members)
                        or any(r['cycle_id']==cycle_id and r['state']=='pending_build' for r in runs.values())):
                    raise ValueError('pending or running Android work')
                blocked = 'staged_recovery_work'
                if unresolved_staging(self.paths.analysis_dir):
                    raise ValueError('staged recovery work exists')
                blocked = 'unhandled_recovery_pointer'
                # New/unknown reference namespaces must not silently authorize deletion.
                if list((self.paths.analysis_dir/'build-evidence'/cycle_id).glob('*')):
                    raise ValueError('unhandled Android recovery pointer')
                blocked = None
            except (CoverageReportError,OSError,ValueError,KeyError,TypeError):
                pass  # The stage-specific bounded reason protects the whole Cycle.
            pairs = {p['reference']['input_set_sha256']:p for p in selected['duplicates']}
            for ref in refs:
                sha = ref['input_set_sha256']
                why = ([blocked] if blocked else []) + protected.get(sha,[])
                pair = pairs.get(sha)
                if not why and pair:
                    try:
                        old = known[sha]
                        new = known[pair['replacement']['input_set_sha256']]
                        self._bind_inputs(old,builds,runs)
                        self._bind_inputs(new,builds,runs)
                        entry = self._tree(old['directory'])
                        candidates.append(dict(entry,reference=ref,replacement=pair['replacement'],
                            replacement_tree=self._tree(new['directory'])))
                        continue
                    except (OSError,ValueError,KeyError,TypeError):
                        why = ['original_inputs_unproven']
                item = known.get(sha)
                comparisons = [] if item is None else [dict(replacement=other['reference'],
                    reason=replacement_reason(item,other)) for other in known.values()
                    if other['inputs']['build_id']==ref['build_id'] and other is not item]
                missing = [] if item is None else sorted(required_outputs(item['inputs'])-item['completion']['outputs'].keys())
                retained.append(dict(reference=ref,reasons=why + [selected['reasons'][sha]],
                    missing_contract_outputs=missing,comparisons=comparisons))
        return dict(schema_version=1,policy='android-independent-cleanup/1',
            runtime_root=str(self.paths.root),snapshot_sha256=identity(snapshot),dry_run=True,
            candidates=candidates,retained=retained,dependencies=dependencies,
            fixed_dependencies=[fixed_dependencies[k] for k in sorted(fixed_dependencies)],
            logical_bytes=sum(c['size'] for c in candidates))
