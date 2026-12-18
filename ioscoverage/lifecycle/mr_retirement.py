"""Offline exact retirement of archived MR rounds; never an automatic GC."""

import hashlib
import json
import sqlite3
from pathlib import Path
from contextlib import contextmanager

from ioscoverage.lifecycle.cleanup import RuntimeDataCleaner, RuntimeCleanupError, _FixedAnalysisState
from ioscoverage.lifecycle.runtime_lock import RuntimeProcessLock, RuntimeLockError
from ioscoverage.lifecycle.secure_delete import SecureRuntimeDeletion, SecureDeletionError
from ioscoverage.storage.cycle_rounds import canonical
from ioscoverage.storage.mr_archive import MRArchiveStore
from ioscoverage.storage.reports import CoverageReportStore, CoverageReportError
from ioscoverage.storage.common import ARTIFACT_STORAGE_NAMES
from ioscoverage.storage.profile_format import payload_name


class MRRoundRetirement:
    """Release only an explicitly selected round, under stopped-service runtime ownership."""

    def __init__(self,paths):
        self.paths=paths
        self.audit=RuntimeDataCleaner(paths)
        self.archives=MRArchiveStore(paths.analysis_dir)

    @contextmanager
    def _database(self,write=False):
        db=sqlite3.connect(self.paths.database.as_uri()+ ("?mode=rw" if write else "?mode=ro"),uri=True,timeout=10)
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA synchronous=FULL')
        try:
            yield db
            if write:
                db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def run(self,cycle_id,number,*,apply=False,expected_plan=None):
        if apply and expected_plan is None:
            raise RuntimeCleanupError('reviewed_plan_required','MR retirement requires an exact offline plan')
        try:
            if not apply:
                return self.plan(cycle_id,number)
            with RuntimeProcessLock(self.paths.server_lock):
                with self._database() as db:
                    prior=db.execute('SELECT * FROM retirement_records WHERE task_id=(SELECT task_id FROM cycle_rounds WHERE cycle_id=? AND round_number=?)',(cycle_id,number)).fetchone()
                if prior is None:
                    plan=self.plan(cycle_id,number)
                    if plan!=expected_plan:
                        raise RuntimeCleanupError('mr_retirement_plan_changed','Archive, lifecycle or exact candidate plan changed')
                    if plan['blocked']:
                        raise RuntimeCleanupError('mr_retirement_blocked','Unresolved dependencies retain this round')
                    with self._database(write=True) as db:
                        db.execute('INSERT INTO retirement_records VALUES(?,?,?)',(plan['task_id'],canonical(plan),canonical({})))
                    progress={}
                else:
                    plan=json.loads(prior['plan_json'])
                    progress=json.loads(prior['progress_json'])
                    if plan!=expected_plan:
                        raise RuntimeCleanupError('mr_retirement_plan_changed','Use the originally prepared exact retirement plan for recovery')
                self._apply(plan,progress)
                return dict(plan,dry_run=False,completed=True,released_bytes=plan['logical_bytes'])
        except RuntimeLockError as error:
            raise RuntimeCleanupError('service_running','Stop the service and drain all readers before MR retirement') from error
        except (CoverageReportError,SecureDeletionError,OSError,ValueError,KeyError,TypeError,sqlite3.Error) as error:
            raise RuntimeCleanupError(getattr(error,'code','mr_retirement_unproven'),'MR archive, dependency or candidate verification failed; retain remaining data') from error

    def _tree(self,path):
        tree=self.audit._directory_tree_identity(path)
        if tree is None or path.is_symlink():
            raise ValueError('unsafe retirement tree')
        return dict(path=path.relative_to(self.paths.root).as_posix(),kind='tree',tree=[list(x) for x in tree],size=sum(x[2] for x in tree))

    def _file(self,path,size=None,sha=None):
        actual=self.audit._identity(path)
        if size is not None and actual!={'size':size,'sha256':sha}:
            raise ValueError('input identity mismatch')
        return dict(path=path.relative_to(self.paths.root).as_posix(),kind='file',**actual)

    def _namespace_entries(self,cycle_id,build_ids):
        """Bind only the finite namespaces whose reference duties this plan releases."""
        root=self.paths.analysis_dir
        entries=set()
        for name,pattern in (('cycle-latest','*'),('cycle-coverage','*/*'),('android-build','*/*'),('android-fixed','*/*')):
            entries.update(path.relative_to(self.paths.root).as_posix() for path in (root/name/cycle_id).glob(pattern))
        entries.update(path.relative_to(self.paths.root).as_posix() for path in (root/'build-evidence'/cycle_id).glob('*'))
        entries.update(path.relative_to(self.paths.root).as_posix() for path in (root/'cycle-latest'/'.failed'/cycle_id).glob('*'))
        for build_id in build_ids:
            for base,pattern in ((root/'single-build'/build_id,'*'),(root/'single-build-diff'/build_id,'*/*'),
                                 (root/'retained-build'/cycle_id/build_id,'*')):
                entries.update(path.relative_to(self.paths.root).as_posix() for path in base.glob(pattern))
        return sorted(entries)

    def _recovery_dependencies(self,cycle_id,keepers,blocked):
        """Reprove the same live recovery boundary for planning and journal recovery."""
        from ioscoverage.lifecycle.analysis_diagnostics import unresolved_staging, managed_failed_inputs
        import time
        if unresolved_staging(self.paths.analysis_dir):
            blocked.append('unresolved_staging')
        failed=list(managed_failed_inputs(self.paths.analysis_dir,cycle_id,time.time()))
        failed+=list((self.paths.analysis_dir/'cycle-latest'/'.failed'/cycle_id).glob('*/failure.json'))
        failed+=list((self.paths.analysis_dir/'.failed').glob('*/inputs.json'))
        for path in failed:
            if cycle_id not in path.read_text():
                continue
            diagnostic=json.loads(path.read_bytes())
            readiness=(path.name=='failure.json' and diagnostic.get('schema_version')==1
                and diagnostic.get('cycle_id')==cycle_id and diagnostic.get('status')=='failed'
                and diagnostic.get('failure_stage')=='input_readiness'
                and diagnostic.get('error') in ('current_build_not_found','current_build_has_no_analyzable_runs'))
            if readiness:
                tree=self._tree(path.parent)
                files={row[0] for row in tree['tree'] if row[1]=='file'}
                if files<={'failure.json','independent-builds.json'} and tree['size']<=1024*1024:
                    complete=True
                    if 'independent-builds.json' in files:
                        outcomes=json.loads((path.parent/'independent-builds.json').read_bytes())
                        complete=outcomes.get('schema_version')==1 and isinstance(outcomes.get('builds'),list) and all(
                            row.get('status')=='complete' for row in outcomes['builds'])
                    if complete:
                        # This is a bounded audit summary, with no pending recovery/analysis duty.
                        keepers.append(tree)
                        continue
            blocked.append('failed_recovery_dependency')

    def plan(self,cycle_id,number):
        """Read-only exact candidates; unknown recovery or references block retirement."""
        if self.audit._unsafe_symlinks():
            raise ValueError("unsafe runtime symlink")
        with self._database() as db:
            db.execute('BEGIN')
            owner=dict(db.execute('SELECT * FROM cycle_rounds WHERE cycle_id=? AND round_number=?',(cycle_id,number)).fetchone())
            builds=[dict(r) for r in db.execute('SELECT * FROM builds WHERE cycle_id=? AND round_number=?',(cycle_id,number))]
            runs=[dict(r) for r in db.execute('SELECT * FROM runs WHERE cycle_id=? AND round_number=?',(cycle_id,number))]
            states=[dict(r) for r in db.execute('SELECT * FROM cycle_analysis_states')]
        if owner['lifecycle']!='archived':
            raise ValueError('round is not archived')
        document=self.archives.load(owner)
        if document['receipts']!=json.loads(owner['cutoff_json']):
            raise ValueError('cutoff archive mismatch')
        candidates=[]
        keepers=[self._tree(self.archives.directory(owner))]
        retained=[]
        blocked=[]
        build_ids={b['id'] for b in builds}
        reports=CoverageReportStore(self.paths.analysis_dir,None)
        # Prepared/recovery state is not inferred from directory age.
        if any(s['status'] in ('queued','running') for s in states):
            blocked.append('pending_or_running_work')
        self._recovery_dependencies(cycle_id,keepers,blocked)
        # Existing validated formal success is read for proof, not copied into the archive.
        state=next((s for s in states if s['cycle_id']==owner['task_id']),None)
        if state and state['latest_success_generation'] is not None:
            CoverageReportStore(self.paths.analysis_dir,_FixedAnalysisState(state)).get_report(cycle_id)
        for build in builds:
            manifest=json.loads(build['manifest_json'])
            base=self.paths.data_dir/'cycles'/cycle_id/'builds'/build['id']
            if hashlib.sha256(canonical(manifest).encode()).hexdigest()!=build['manifest_sha256']:
                raise ValueError('Build manifest mismatch')
            if json.loads((base/'manifest.json').read_bytes())!=manifest:
                raise ValueError('persisted manifest mismatch')
            for role,desc in manifest['artifacts'].items():
                path=base/'artifacts'/ARTIFACT_STORAGE_NAMES[role]
                if path.exists():
                    candidates.append(self._file(path,desc['size'],desc['sha256']))
                else:
                    from ioscoverage.storage.retained_evidence import RetainedBuildEvidenceStore
                    if not RetainedBuildEvidenceStore(self.paths.analysis_dir).build_artifact_is_retained(cycle_id,build['id'],build['manifest_sha256'],role):
                        raise ValueError('unexplained missing artifact')
            pointer=self.paths.analysis_dir/'build-evidence'/cycle_id/(build['id']+'.json')
            if pointer.exists():
                from ioscoverage.storage.build_evidence import BuildEvidenceStore
                ref=next((r for r in BuildEvidenceStore(self.paths.analysis_dir).references(cycle_id) if r['build_id']==build['id']),None)
                if ref is None:
                    raise ValueError('invalid independent pointer')
                BuildEvidenceStore(self.paths.analysis_dir).inputs(ref)
                candidates.append(self._file(pointer))
            for directory in sorted((self.paths.analysis_dir/'single-build'/build['id']).glob('*')):
                reports._validate_result_directory(directory,'completion.json','input_set_sha256',directory.name)
                inputs=reports._load_json(directory/'inputs.json')
                if inputs['cycle_id']!=cycle_id or inputs['build_id']!=build['id']:
                    raise ValueError('single Build owner mismatch')
                candidates.append(self._tree(directory))
            for directory in sorted((self.paths.analysis_dir/'single-build-diff'/build['id']).glob('*/*')):
                reports._validate_result_directory(directory,'completion.json','diff_set_sha256',directory.name)
                candidates.append(self._tree(directory))
            from ioscoverage.storage.retained_evidence import RetainedBuildEvidenceStore
            retained_store=RetainedBuildEvidenceStore(self.paths.analysis_dir)
            for directory in sorted((self.paths.analysis_dir/'retained-build'/cycle_id/build['id']).glob('*')):
                retained_store._load_directory(directory)
                candidates.append(self._tree(directory))
        for run in runs:
            base=self.paths.data_dir/'cycles'/cycle_id/'runs'/run['id']
            metadata=json.loads((base/'metadata.json').read_bytes())
            if hashlib.sha256(canonical(metadata).encode()).hexdigest()!=run['metadata_sha256']:
                raise ValueError('Run metadata mismatch')
            path=base/payload_name(metadata)
            if path.exists():
                candidates.append(self._file(path,run['payload_size'],run['payload_sha256']))
            else:
                from ioscoverage.storage.retained_evidence import RetainedBuildEvidenceStore
                if not RetainedBuildEvidenceStore(self.paths.analysis_dir).run_is_retained(cycle_id,run['build_id'],run):
                    raise ValueError('unexplained missing Run')
        retiring_formals=[]
        for directory in sorted((self.paths.analysis_dir/'cycle-coverage'/cycle_id).glob('*/*')):
            if directory.parent.name not in build_ids:
                keepers.append(self._tree(directory))
                continue
            reports._validate_result_directory(directory,'complete.json','cycle_input_set_sha256',directory.name)
            retiring_formals.append(directory)
            candidates.append(self._tree(directory))
        for directory in sorted((self.paths.analysis_dir/'cycle-latest'/cycle_id).glob('*')):
            reports._validate_result_directory(directory,'complete.json','orchestration_input_sha256',directory.name)
            summary=reports._load_json(directory/'summary.json')
            if summary['current_build_id'] in build_ids:
                candidates.append(self._tree(directory))
            else:
                keepers.append(self._tree(directory))
        # Android full formal/raw/fixed proof is reused, including history and failed recovery.
        if document['platform']=='android':
            self._android(cycle_id,build_ids,retiring_formals,candidates,keepers,retained,blocked)
        line_root=self.paths.analysis_dir/'mr-line-state'/cycle_id
        if number>1:
            line_root=line_root/('round-'+str(number))
        from ioscoverage.storage.mr_line_state import MRLineState
        facts=MRLineState(self.paths.analysis_dir,document['project'],cycle_id,'jacoco' if document['platform']=='android' else 'llvm',number)
        facts.load()
        if facts.retryable:
            blocked.append('invalid_line_state')
        for digest in facts.references:
            candidates.append(self._file(line_root/(digest+'.json')))
        # Any surviving formal/reference mentioning an owned Build protects its entire closure.
        for keeper in keepers[1:]:
            directory=self.paths.root/keeper['path']
            for name in ('inputs.json','manifest.json','results.json'):
                path=directory/name
                if path.exists() and any(build_id in path.read_text() for build_id in build_ids):
                    blocked.append('surviving_consumer')
        # Archive itself must cold-read with all proposed old paths absent; its reader has no old-data dependencies.
        self.archives.load(owner)
        if blocked:
            retained.extend(dict(path=c['path'],reason='round_dependency_blocked') for c in candidates)
            candidates=[]
        candidates.sort(key=lambda c:(0 if '/build-evidence/' in c['path'] else 1,c['path']))
        return dict(policy='mr-round-retirement/1',cycle_id=cycle_id,round_number=number,task_id=owner['task_id'],
            archive_id=owner['archive_id'],revision=owner['revision'],dry_run=True,
            build_ids=sorted(build_ids),namespace_entries=self._namespace_entries(cycle_id,build_ids),candidates=candidates,
            keepers=keepers,retained=retained,blocked=sorted(set(blocked)),logical_bytes=sum(c['size'] for c in candidates))

    def _android(self,cycle_id,build_ids,retiring_formals,candidates,keepers,retained,blocked):
        from ioscoverage.lifecycle.android_independent_cleanup import AndroidIndependentCleaner
        from ioscoverage.storage.android_evidence import references
        from ioscoverage.storage.android_selection import metadata,validate
        helper=AndroidIndependentCleaner(self.paths)
        refs=references(self.paths.analysis_dir,cycle_id)
        known={}
        fixed={}
        for ref in refs:
            item=metadata(self.paths.analysis_dir,cycle_id,ref,require_contract=False)
            validate(item,self.paths.analysis_dir)
            known[ref['input_set_sha256']]=item
        protected,_=helper._formal_dependencies(cycle_id,known,fixed,retiring_paths=set(retiring_formals))
        all_dirs=list((self.paths.analysis_dir/'android-build'/cycle_id).glob('*/*'))
        if len(all_dirs)!=len(refs):
            blocked.append('unknown_android_recovery')
        retiring=[]
        survivors=[]
        for sha,item in known.items():
            if item['inputs']['build_id'] in build_ids and sha not in protected:
                candidates.append(self._tree(item['directory']))
                retiring.append(item)
            else:
                survivors.append(item)
                keepers.append(self._tree(item['directory']))
                if item['inputs']['build_id'] in build_ids:
                    blocked.append('android_surviving_formal_or_recovery')
        survivor_fixed={item['fixed']['directory'] for item in survivors if item.get('fixed')}
        survivor_fixed.update(self.paths.root/p for p in fixed)
        for directory in {item['fixed']['directory'] for item in retiring if item.get('fixed')}:
            if directory in survivor_fixed:
                keepers.append(self._tree(directory))
                retained.append(dict(path=directory.relative_to(self.paths.root).as_posix(),reason='shared_fixed_consumer'))
            else:
                candidates.append(self._tree(directory))

    def _apply(self,plan,progress):
        """Prepare before discovery invalidation, then journal every quarantine transition."""
        with self._database() as db:
            owner=dict(db.execute('SELECT * FROM cycle_rounds WHERE task_id=?',(plan['task_id'],)).fetchone())
            if owner['archive_id']!=plan['archive_id'] or owner['revision']!=plan['revision'] or owner['lifecycle']!='archived':
                raise ValueError('lifecycle drift')
        self.archives.load(owner)
        if set(self._namespace_entries(plan['cycle_id'],plan['build_ids']))-set(plan['namespace_entries']):
            raise ValueError('new consumer or recovery object appeared after planning')
        recovery_keepers=[]
        recovery_blocked=[]
        self._recovery_dependencies(plan['cycle_id'],recovery_keepers,recovery_blocked)
        if recovery_blocked or any(keeper not in plan['keepers'] for keeper in recovery_keepers):
            raise ValueError('new failed or recovery dependency appeared after planning')
        with self._database() as db:
            if db.execute("SELECT 1 FROM cycle_analysis_states WHERE status IN ('queued','running') LIMIT 1").fetchone():
                raise ValueError('analysis obligations appeared')
        def journal(stage,path,quarantine):
            key=next((key for key,value in progress.items() if value.get('quarantine')==path),path)
            progress[key]=dict(stage=stage,quarantine=quarantine)
            with self._database(write=True) as db:
                db.execute('UPDATE retirement_records SET progress_json=? WHERE task_id=?',(canonical(progress),plan['task_id']))
        keepers=[(Path(k['path']),[tuple(x) for x in k['tree']]) for k in plan['keepers']]
        with SecureRuntimeDeletion(self.paths.root,operation_observer=journal) as secure:
            for dependency in keepers:
                secure.verify_tree(*dependency)
            # Prove every remaining candidate before the first irreversible removal.
            for candidate in plan['candidates']:
                record=progress.get(candidate['path'],{})
                source=self.paths.root/candidate['path']
                if record.get('stage')=='deleted':
                    if source.exists() or source.is_symlink():
                        raise ValueError('retired name recreated')
                    continue
                isolated=self.paths.root/record['quarantine'] if record.get('quarantine') else None
                if record.get('stage') in ('isolated','validated') and (source.exists() or source.is_symlink()):
                    raise ValueError('isolated name recreated')
                path=isolated if isolated is not None and isolated.exists() else source
                if record.get('stage')=='validated' and not path.exists():
                    continue
                relative=path.relative_to(self.paths.root)
                if candidate['kind']=='file':
                    secure.verify_file(relative,candidate['size'],candidate['sha256'])
                else:
                    tree=[tuple(x) for x in candidate['tree']]
                    if record.get('stage')=='validated':
                        remaining=self.audit._directory_tree_identity(path)
                        if remaining is None or not set(remaining)<=set(tree):
                            raise ValueError('partially deleted candidate drift')
                        tree=remaining
                    secure.verify_tree(relative,tree)
            for candidate in plan['candidates']:
                record=progress.get(candidate['path'],{})
                if record.get('stage')=='deleted':
                    if (self.paths.root/candidate['path']).exists():
                        raise ValueError('retired name recreated')
                    continue
                path=Path(candidate['path'])
                quarantine=record.get('quarantine')
                if record.get('stage') in ('isolated','validated') and (self.paths.root/path).exists():
                    raise ValueError('isolated candidate name recreated')
                if quarantine and (self.paths.root/quarantine).exists():
                    if (self.paths.root/path).exists():
                        raise ValueError('candidate name recreated')
                    path=Path(quarantine)
                elif record.get('stage')=='validated':
                    # Deletion may have completed before its SQLite acknowledgement.
                    if not (self.paths.root/path).exists():
                        progress[candidate['path']]=dict(stage='deleted',quarantine=quarantine)
                        with self._database(write=True) as db:
                            db.execute('UPDATE retirement_records SET progress_json=? WHERE task_id=?',(canonical(progress),plan['task_id']))
                        continue
                if candidate['kind']=='file':
                    secure.verify_file(path,candidate['size'],candidate['sha256'])
                    secure.delete_file(path,candidate['size'],candidate['sha256'],retained_trees=keepers)
                else:
                    tree=[tuple(x) for x in candidate['tree']]
                    if record.get('stage')=='validated':
                        remaining=self.audit._directory_tree_identity(self.paths.root/path)
                        if remaining is None or not set(remaining)<=set(tree):
                            raise ValueError('partially deleted tree drift')
                        tree=remaining
                    secure.verify_tree(path,tree)
                    secure.delete_tree(path,tree,retained_trees=keepers)
