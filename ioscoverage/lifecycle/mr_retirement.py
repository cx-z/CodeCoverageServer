"""Exact journaled retirement of verified archived MR rounds, online or offline."""

import hashlib
import json
import sqlite3
from pathlib import Path
from contextlib import contextmanager

from ioscoverage.lifecycle.cleanup import RuntimeDataCleaner, RuntimeCleanupError, _FixedAnalysisState
from ioscoverage.lifecycle.runtime_lock import RuntimeProcessLock, RuntimeLockError
from ioscoverage.lifecycle.secure_delete import SecureRuntimeDeletion, SecureDeletionError
from ioscoverage.storage.cycle_rounds import canonical, CycleRoundMixin
from ioscoverage.storage.mr_archive import MRArchiveStore
from ioscoverage.storage.reports import CoverageReportStore, CoverageReportError
from ioscoverage.storage.common import ARTIFACT_STORAGE_NAMES
from ioscoverage.storage.profile_format import payload_name


class MRRoundRetirement:
    """Release a verified round through one exact, resumable deletion journal."""

    def __init__(self,paths,*,automatic=False):
        self.paths=paths
        self.audit=RuntimeDataCleaner(paths)
        self.archives=MRArchiveStore(paths.analysis_dir)
        self.automatic=automatic

    @contextmanager
    def critical_section(self,event=None):
        """Keep the service lease alive until guarded publication/deletion has finished."""
        if event is not None:
            event.set()
        try:
            yield
        finally:
            if event is not None:
                event.clear()

    def run_online(self, cycle_id, number, process_lock, scheduler, store, cancellation_event=None, critical_event=None):
        """Drain consumers under the existing service lease, then resume exact journals."""
        if not process_lock.is_acquired or process_lock.path != self.paths.server_lock.resolve():
            raise RuntimeCleanupError('runtime_lock_not_owned','Runtime ownership is required')
        if not self.automatic:
            return MRRoundRetirement(self.paths,automatic=True).run_online(
                cycle_id,number,process_lock,scheduler,store,cancellation_event,critical_event)
        paused=False
        try:
            scheduler.pause_and_wait_idle(cancellation_event=cancellation_event)
            paused=True
            with store.reader_gate.drain(cancellation_event), store.maintenance_guard(cancellation_event), self.critical_section(critical_event):
                with self._database() as db:
                    row=db.execute('SELECT * FROM retirement_records WHERE task_id=?',
                        (store.get_round(cycle_id,number)['task_id'],)).fetchone()
                if row is not None:
                    prior,progress=json.loads(row['plan_json']),json.loads(row['progress_json'])
                    if not all(progress.get(c['path'],{}).get('stage')=='deleted' for c in prior['candidates']):
                        self._apply(prior,progress)
                # Re-inventory after each journal, including legacy incomplete plans. A
                # deleted candidate list is never itself a retention-scope certificate.
                plan=self.plan(cycle_id,number)
                if plan['blocked']:
                    raise RuntimeCleanupError('mr_retirement_blocked','Unresolved consumers or ownership retain data')
                from ioscoverage.lifecycle.mr_retirement_claims import RetirementClaims
                RetirementClaims(self,plan['task_id']).admit(plan['candidates'])
                if row is not None:
                    changed=bool(plan['candidates'] or plan.get('unattributed'))
                    old={c['path']:c for c in prior['candidates']}
                    old.update({c['path']:c for c in plan['candidates']})
                    plan['candidates']=list(old.values())
                    plan['attempt_audit']=prior.get('attempt_audit',[])+plan.get('attempt_audit',[])
                    missing={c['path']:c for c in prior.get('missing_inputs',[])}
                    missing.update({c['path']:c for c in plan.get('missing_inputs',[])})
                    plan['missing_inputs']=list(missing.values())
                    plan['logical_bytes']=sum(c['size'] for c in plan['candidates'])
                    if changed:
                        progress.pop('_verification',None)
                else:
                    progress={}
                with self._database(write=True) as db:
                    db.execute('INSERT OR REPLACE INTO retirement_records VALUES(?,?,?)',
                        (plan['task_id'],canonical(plan),canonical(progress)))
                self._apply(plan,progress)
                verification=self._verify_remaining(plan)
                progress['_verification']=verification
                if verification['complete']:
                    for candidate in plan['candidates']:
                        if 'tree' in candidate:
                            candidate['tree_sha256']=hashlib.sha256(canonical(candidate.pop('tree')).encode()).hexdigest()
                with self._database(write=True) as db:
                    db.execute('UPDATE retirement_records SET plan_json=?,progress_json=? WHERE task_id=?',
                        (canonical(plan),canonical(progress),plan['task_id']))
                    db.execute('UPDATE cycle_rounds SET blocked_reason=? WHERE task_id=?',
                        (None if verification['complete'] else 'retirement:residual_data',plan['task_id']))
                if not verification['complete']:
                    raise RuntimeCleanupError('mr_retirement_residual_data','Remaining data has no permitted retention proof')
                return dict(plan,completed=True,verification=verification,dry_run=False)
        except Exception as error:
            with self._database(write=True) as db:
                db.execute('UPDATE cycle_rounds SET blocked_reason=? WHERE cycle_id=? AND round_number=? AND lifecycle=\'archived\'',
                    ('retirement:'+getattr(error,'code','verification_failed')[:110],cycle_id,number))
            raise
        finally:
            if paused:
                scheduler.resume()

    def _inventory(self,owner,build_ids):
        from ioscoverage.lifecycle.mr_round_inventory import MRRoundInventory
        with self._database() as db:
            rounds=[dict(r) for r in db.execute('SELECT * FROM cycle_rounds WHERE cycle_id=?',(owner['cycle_id'],))]
            others={r[0] for r in db.execute('SELECT id FROM builds UNION SELECT id FROM runs UNION SELECT id FROM coverage_cycles')}-set(build_ids)-{owner['cycle_id']}
            build_owners={r['id']:r['cycle_id'] for r in db.execute('SELECT id,cycle_id FROM builds')}
            cycle_ids={r[0] for r in db.execute('SELECT id FROM coverage_cycles')}
        if all(r['lifecycle']=='archived' for r in rounds):
            for other in rounds:
                self.archives.load(other)
        return MRRoundInventory(self.paths,owner,build_ids,rounds,others,build_owners,cycle_ids)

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
                    from ioscoverage.lifecycle.mr_retirement_claims import RetirementClaims
                    RetirementClaims(self,plan['task_id']).admit(plan['candidates'])
                    with self._database(write=True) as db:
                        db.execute('INSERT INTO retirement_records VALUES(?,?,?)',(plan['task_id'],canonical(plan),canonical({})))
                    progress={}
                else:
                    plan=json.loads(prior['plan_json'])
                    progress=json.loads(prior['progress_json'])
                    if plan!=expected_plan:
                        raise RuntimeCleanupError('mr_retirement_plan_changed','Use the originally prepared exact retirement plan for recovery')
                self._apply(plan,progress)
                return dict(plan,dry_run=False,completed=False,journal_completed=True,
                    retirement_status='verification_pending',released_bytes=plan['logical_bytes'])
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

    def _namespace_entries(self,cycle_id,build_ids,owner=None):
        """Bind only the finite namespaces whose reference duties this plan releases."""
        root=self.paths.analysis_dir
        entries=set()
        for name,pattern in (('cycle-latest','*'),('cycle-coverage','*/*'),('android-build','*/*'),('android-fixed','*/*')):
            for path in (root/name/cycle_id).glob(pattern):
                if self.automatic:
                    if name=='cycle-latest':
                        try:
                            if json.loads((path/'summary.json').read_bytes()).get('current_build_id') not in build_ids:
                                continue
                        except (OSError,ValueError,TypeError):
                            pass  # Unreadable owned-cycle output remains a drift boundary.
                    elif path.parent.name not in build_ids:
                        continue
                entries.add(path.relative_to(self.paths.root).as_posix())
        inventory=self._inventory(owner,build_ids) if self.automatic else None
        evidence=inventory.evidence_entries() if inventory is not None else (root/'build-evidence'/cycle_id).glob('*')
        entries.update(path.relative_to(self.paths.root).as_posix() for path in evidence)
        failed=(root/'cycle-latest'/'.failed'/cycle_id).glob('*')
        if self.automatic:
            failed=(path for path in failed if inventory._owns(path))
        entries.update(path.relative_to(self.paths.root).as_posix() for path in failed)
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
            receipt_inventory=CycleRoundMixin.input_inventory(db,cycle_id,number)
            states=[dict(r) for r in db.execute('SELECT * FROM cycle_analysis_states')]
        if owner['lifecycle']!='archived':
            raise ValueError('round is not archived')
        document=self.archives.load(owner)
        if document['receipts']!=json.loads(owner['cutoff_json']) or document['receipts']!=receipt_inventory:
            raise ValueError('cutoff archive mismatch')
        candidates=[]
        receipt_keepers=[]
        missing_inputs=[]
        keepers=[self._tree(self.archives.directory(owner))]
        retained=[]
        blocked=[]
        build_ids={b['id'] for b in builds}
        reports=CoverageReportStore(self.paths.analysis_dir,None)
        # Prepared/recovery state is not inferred from directory age.
        if any(s['status']=='running' or s['status']=='queued' and (not self.automatic or s['cycle_id']==owner['task_id']) for s in states):
            blocked.append('pending_or_running_work')
        attempts=[]
        unknown=[]
        if self.automatic:
            inventory=self._inventory(owner,build_ids)
            attempts,unknown=inventory.attempts()
            # No producer is running and HTTP/storage writers have drained. These
            # namespaces are private unpublished scratch; no receipt, formal or
            # recovery API follows them. Queued jobs allocate fresh workspaces.
            # A known different owner stays outside this round's authority.
            abandoned=[p for p in unknown if p.is_dir() and not p.is_symlink()
                and ('.staging' in p.parts or not any(p.iterdir()))]
            attempts+=abandoned
            unknown=[p for p in unknown if p not in abandoned]
            candidates.extend(self._tree(path) for path in attempts)
        else:
            self._recovery_dependencies(cycle_id,keepers,blocked)
        # Existing validated formal success is read for proof, not copied into the archive.
        state=next((s for s in states if s['cycle_id']==owner['task_id']),None)
        if not self.automatic and state and state['latest_success_generation'] is not None:
            CoverageReportStore(self.paths.analysis_dir,_FixedAnalysisState(state)).get_report(cycle_id)
        for build in builds:
            manifest=json.loads(build['manifest_json'])
            base=self.paths.data_dir/'cycles'/cycle_id/'builds'/build['id']
            if hashlib.sha256(canonical(manifest).encode()).hexdigest()!=build['manifest_sha256']:
                raise ValueError('Build manifest mismatch')
            if json.loads((base/'manifest.json').read_bytes())!=manifest:
                raise ValueError('persisted manifest mismatch')
            receipt_keepers.append(self._file(base/'manifest.json'))
            for role,desc in manifest['artifacts'].items():
                path=base/'artifacts'/ARTIFACT_STORAGE_NAMES[role]
                if path.exists():
                    candidates.append(self._file(path,**({} if self.automatic else dict(size=desc['size'],sha=desc['sha256']))))
                else:
                    from ioscoverage.storage.retained_evidence import RetainedBuildEvidenceStore
                    if self.automatic:
                        if not self._journaled_missing(owner,path):
                            missing_inputs.append(dict(path=path.relative_to(self.paths.root).as_posix(),**desc,outcome='unavailable_before_retirement'))
                    elif not RetainedBuildEvidenceStore(self.paths.analysis_dir).build_artifact_is_retained(cycle_id,build['id'],build['manifest_sha256'],role):
                        raise ValueError('unexplained missing artifact')
            pointer=self.paths.analysis_dir/'build-evidence'/cycle_id/(build['id']+'.json')
            if pointer.exists():
                if not self.automatic:
                    from ioscoverage.storage.build_evidence import BuildEvidenceStore
                    ref=next((r for r in BuildEvidenceStore(self.paths.analysis_dir).references(cycle_id) if r['build_id']==build['id']),None)
                    if ref is None:
                        raise ValueError('invalid independent pointer')
                    BuildEvidenceStore(self.paths.analysis_dir).inputs(ref)
                candidates.append(self._file(pointer))
            for directory in sorted((self.paths.analysis_dir/'single-build'/build['id']).glob('*')):
                if not self.automatic:
                    reports._validate_result_directory(directory,'completion.json','input_set_sha256',directory.name)
                    inputs=reports._load_json(directory/'inputs.json')
                    if inputs['cycle_id']!=cycle_id or inputs['build_id']!=build['id']:
                        raise ValueError('single Build owner mismatch')
                candidates.append(self._tree(directory))
            for directory in sorted((self.paths.analysis_dir/'single-build-diff'/build['id']).glob('*/*')):
                if not self.automatic:
                    reports._validate_result_directory(directory,'completion.json','diff_set_sha256',directory.name)
                candidates.append(self._tree(directory))
            from ioscoverage.storage.retained_evidence import RetainedBuildEvidenceStore
            retained_store=RetainedBuildEvidenceStore(self.paths.analysis_dir)
            for directory in sorted((self.paths.analysis_dir/'retained-build'/cycle_id/build['id']).glob('*')):
                if not self.automatic:
                    retained_store._load_directory(directory)
                candidates.append(self._tree(directory))
        for run in runs:
            base=self.paths.data_dir/'cycles'/cycle_id/'runs'/run['id']
            metadata=json.loads((base/'metadata.json').read_bytes())
            if hashlib.sha256(canonical(metadata).encode()).hexdigest()!=run['metadata_sha256']:
                raise ValueError('Run metadata mismatch')
            if (base/'upload.sha256').read_text().strip()!=run['payload_sha256']:
                raise ValueError('Run receipt mismatch')
            receipt_keepers.extend((self._file(base/'metadata.json'),self._file(base/'upload.sha256')))
            path=base/payload_name(metadata)
            if path.exists():
                candidates.append(self._file(path,**({} if self.automatic else dict(size=run['payload_size'],sha=run['payload_sha256']))))
            else:
                from ioscoverage.storage.retained_evidence import RetainedBuildEvidenceStore
                if self.automatic:
                    if not self._journaled_missing(owner,path):
                        missing_inputs.append(dict(path=path.relative_to(self.paths.root).as_posix(),size=run['payload_size'],
                            sha256=run['payload_sha256'],outcome='unavailable_before_retirement'))
                elif not RetainedBuildEvidenceStore(self.paths.analysis_dir).run_is_retained(cycle_id,run['build_id'],run):
                    raise ValueError('unexplained missing Run')
        retiring_formals=[]
        for directory in sorted((self.paths.analysis_dir/'cycle-coverage'/cycle_id).glob('*/*')):
            if directory.parent.name not in build_ids:
                keepers.append(self._tree(directory))
                continue
            if not self.automatic:
                reports._validate_result_directory(directory,'complete.json','cycle_input_set_sha256',directory.name)
            retiring_formals.append(directory)
            candidates.append(self._tree(directory))
        for directory in sorted((self.paths.analysis_dir/'cycle-latest'/cycle_id).glob('*')):
            if not self.automatic:
                reports._validate_result_directory(directory,'complete.json','orchestration_input_sha256',directory.name)
            try:
                summary=reports._load_json(directory/'summary.json')
                current_build=summary['current_build_id']
            except (CoverageReportError,OSError,ValueError,KeyError,TypeError):
                if not self.automatic or not inventory.all_archived:
                    raise
                current_build=None
            if current_build in build_ids or (self.automatic and inventory.all_archived
                    and current_build not in inventory.build_owners):
                candidates.append(self._tree(directory))
            else:
                keepers.append(self._tree(directory))
        # Android full formal/raw/fixed proof is reused, including history and failed recovery.
        if document['platform']=='android':
            released=set(build_ids)
            self._android(cycle_id,build_ids,retiring_formals,candidates,keepers,retained,blocked,released_build_ids=released)
        line_root=self.paths.analysis_dir/'mr-line-state'/cycle_id
        if number>1:
            line_root=line_root/('round-'+str(number))
        from ioscoverage.storage.mr_line_state import MRLineState
        facts=MRLineState(self.paths.analysis_dir,document['project'],cycle_id,'jacoco' if document['platform']=='android' else 'llvm',number)
        if self.automatic:
            candidates.extend(self._file(p) for p in line_root.glob('*.json'))
        else:
            facts.load()
            if facts.retryable:
                blocked.append('invalid_line_state')
            for digest in facts.references:
                candidates.append(self._file(line_root/(digest+'.json')))
        # Any surviving formal/reference mentioning an owned Build protects its entire closure.
        for keeper in keepers[1:] if not self.automatic else []:
            directory=self.paths.root/keeper['path']
            for name in ('inputs.json','manifest.json','results.json'):
                path=directory/name
                if path.exists() and any(build_id in path.read_text() for build_id in build_ids):
                    blocked.append('surviving_consumer')
        # Archive itself must cold-read with all proposed old paths absent; its reader has no old-data dependencies.
        self.archives.load(owner)
        if self.automatic:
            # Owned receipt directories may also contain abandoned extracted/temporary
            # files. They have no reader after the archive switch; keep exact replay
            # metadata and journal every other actual byte, including unknown filenames.
            data_bases=[self.paths.data_dir/'cycles'/cycle_id/'builds'/b for b in build_ids]
            data_bases += [self.paths.data_dir/'cycles'/cycle_id/'runs'/r['id'] for r in runs]
            allowed={base/('manifest.json' if base.parent.name=='builds' else 'metadata.json') for base in data_bases}
            allowed.update(base/'upload.sha256' for base in data_bases if base.parent.name=='runs')
            covered={self.paths.root/c['path'] for c in candidates}
            for base in data_bases:
                for path in sorted(base.rglob('*')):
                    if path.is_file() and path not in allowed and not any(path==p or path.is_relative_to(p) for p in covered):
                        candidates.append(self._file(path))
            # Orphan container candidates subsume their discovered children. They
            # cannot simultaneously be keepers after all owning archives validate.
            unique=[]
            for candidate in sorted(candidates,key=lambda c:(len(Path(c['path']).parts),c['path'])):
                if not any(candidate['path']==c['path'] or c['kind']=='tree' and Path(candidate['path']).is_relative_to(c['path']) for c in unique):
                    unique.append(candidate)
            candidates=unique
            keepers=[k for k in keepers if not any(k['path']==c['path'] or c['kind']=='tree' and Path(k['path']).is_relative_to(c['path']) for c in candidates)]
        if blocked:
            retained.extend(dict(path=c['path'],reason='round_dependency_blocked') for c in candidates)
            candidates=[]
        candidates.sort(key=lambda c:(0 if '/build-evidence/' in c['path'] else 1,c['path']))
        return dict(policy='mr-round-retirement/2' if self.automatic else 'mr-round-retirement/1',cycle_id=cycle_id,round_number=number,task_id=owner['task_id'],
            archive_id=owner['archive_id'],revision=owner['revision'],dry_run=True,
            build_ids=sorted(build_ids),namespace_entries=self._namespace_entries(cycle_id,build_ids,owner),candidates=candidates,
            keepers=keepers,retained=retained,blocked=sorted(set(blocked)),logical_bytes=sum(c['size'] for c in candidates),
            **({'receipt_keepers':receipt_keepers,'missing_inputs':missing_inputs,'unattributed':[p.relative_to(self.paths.root).as_posix() for p in unknown],
                'attempt_audit':[dict(path=c['path'],size=c['size'],tree_sha256=hashlib.sha256(canonical(c['tree']).encode()).hexdigest(),outcome='abandoned_unpublished_workspace' if self.paths.root/c['path'] in abandoned else 'stopped_round_ended',errors=inventory.audit(self.paths.root/c['path'])) for c in candidates if c['kind']=='tree' and self.paths.root/c['path'] in attempts]} if self.automatic else {}))

    def _journaled_missing(self,owner,path):
        """Only an exact earlier deletion record explains an absent accepted input."""
        if not self.automatic:
            return False
        with self._database() as db:
            row=db.execute('SELECT plan_json,progress_json FROM retirement_records WHERE task_id=?',(owner['task_id'],)).fetchone()
        if row is None:
            return False
        relative=path.relative_to(self.paths.root).as_posix()
        plan=json.loads(row[0])
        return (any(c['path']==relative for c in plan.get('missing_inputs',[])) or
                any(c['path']==relative for c in plan['candidates']) and json.loads(row[1]).get(relative,{}).get('stage')=='deleted')

    def _verify_remaining(self,plan):
        """Reconcile actual files, rather than certifying only journal deletion counts."""
        with self._database() as db:
            owner=dict(db.execute('SELECT * FROM cycle_rounds WHERE task_id=?',(plan['task_id'],)).fetchone())
            receipt_inventory=CycleRoundMixin.input_inventory(db,plan['cycle_id'],plan['round_number'])
            runs=[dict(r) for r in db.execute('SELECT * FROM runs WHERE cycle_id=? AND round_number=?',
                (plan['cycle_id'],plan['round_number']))]
        if self.archives.load(owner)['receipts']!=receipt_inventory:
            raise ValueError('archive receipt inventory changed')
        inventory=self._inventory(owner,plan['build_ids'])
        attempts,unknown=inventory.attempts()
        # Do not certify scope from the planner's candidate/ownership filters.
        # Re-enumerate physical scratch; only a proven durable other owner can
        # exclude a surviving entry from this round's residual accounting.
        scratch=[p for p in inventory.unpublished_entries() if not inventory._other_owner(p)]
        unknown=sorted(set(unknown)|set(scratch))
        cycle=plan['cycle_id']
        root=self.paths.analysis_dir
        line_root=root/'mr-line-state'/cycle
        if plan['round_number']>1:
            line_root=line_root/('round-'+str(plan['round_number']))
        scoped=list(attempts)+scratch+[self.archives.directory(owner)]
        scoped.extend(root/'cycle-latest'/cycle/c['path'].split('/')[-1] for c in plan['candidates']
            if c['path'].startswith('analysis/cycle-latest/'+cycle+'/'))
        scoped.extend(self.paths.data_dir/'cycles'/cycle/'runs'/r['id'] for r in runs)
        files=set(inventory.files(scoped))
        files.update(line_root.glob('*.json'))
        files.update(inventory.evidence_entries())
        allowed=set()
        for build in plan['build_ids']:
            allowed.add(self.paths.data_dir/'cycles'/cycle/'builds'/build/'manifest.json')
        for run in runs:
            base=self.paths.data_dir/'cycles'/cycle/'runs'/run['id']
            allowed.update((base/'metadata.json',base/'upload.sha256'))
        keepers=[self.paths.root/k['path'] for k in plan['keepers']]
        residual=[]
        categories={'archive':0,'receipts':0,'shared':0,'residual':0}
        for path in sorted(files):
            if path.is_symlink():
                category='residual'
                size=0
            else:
                size=path.stat().st_size
                if path in allowed:
                    category='receipts'
                elif path.is_relative_to(self.archives.directory(owner)):
                    category='archive'
                elif any(path.is_relative_to(k) for k in keepers[1:]):
                    category='shared'
                else:
                    category='residual'
            categories[category]+=size
            if category=='residual':
                residual.append(path.relative_to(self.paths.root).as_posix())
        # Recreated deleted names and unknown objects are never silently accepted.
        residual.extend(c['path'] for c in plan['candidates'] if (self.paths.root/c['path']).exists())
        return dict(complete=not residual and not unknown,archive_id=plan['archive_id'],
            categories_bytes=categories,residual=sorted(set(residual)),
            unattributed=[p.relative_to(self.paths.root).as_posix() for p in unknown],
            shared_consumers=plan['retained'])

    def _android(self,cycle_id,build_ids,retiring_formals,candidates,keepers,retained,blocked,*,released_build_ids=None):
        from ioscoverage.lifecycle.android_independent_cleanup import AndroidIndependentCleaner
        from ioscoverage.storage.android_evidence import references
        from ioscoverage.storage.android_selection import metadata,validate
        helper=AndroidIndependentCleaner(self.paths)
        if self.automatic:
            import re
            from ioscoverage.analysis.android.publication import file_identity
            base=self.paths.analysis_dir/'android-build'/cycle_id
            other_builds={p.name for p in base.glob('*')}-build_ids
            refs=references(self.paths.analysis_dir,cycle_id,other_builds)
            refs += [dict(build_id=build,input_set_sha256=p.name,completion=file_identity(p/'complete.json'))
                for build in build_ids for p in (base/build).glob('*')
                if re.fullmatch('[0-9a-f]{64}',p.name) and (p/'complete.json').is_file()]
        else:
            refs=references(self.paths.analysis_dir,cycle_id)
        known={}
        fixed={}
        for ref in refs:
            try:
                item=metadata(self.paths.analysis_dir,cycle_id,ref,require_contract=False)
                validate(item,self.paths.analysis_dir)
            except (CoverageReportError,OSError,ValueError,KeyError,TypeError):
                if not self.automatic or ref['build_id'] not in build_ids:
                    raise
                # The archive either verified this evidence or explicitly records
                # unavailable coverage. Surviving formal consumers still validate
                # their exact raw/fixed/history closure below and can reject release.
                continue
            known[ref['input_set_sha256']]=item
        protected,consumers=helper._formal_dependencies(cycle_id,known,fixed,retiring_paths=set(retiring_formals),
            released_build_ids=(released_build_ids or build_ids) if self.automatic else frozenset(),
            retiring_orchestrations={self.paths.root/c['path'] for c in candidates if c['path'].startswith('analysis/cycle-latest/'+cycle_id+'/')} if self.automatic else frozenset())
        if self.automatic:
            keepers.extend(self._tree(self.paths.root/c['relative']) for c in consumers)
        all_dirs=list((self.paths.analysis_dir/'android-build'/cycle_id).glob('*/*'))
        if self.automatic:
            discovered={item['directory'] for item in known.values()}
            for directory in all_dirs:
                if directory not in discovered and directory.parent.name in build_ids:
                    candidates.append(self._tree(directory))
            # Fixed objects are owned by immutable Build ID; release unreferenced
            # attempts as well as the ones reachable through valid independents.
        elif len(all_dirs)!=len(refs):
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
                    if self.automatic:
                        retained.append(dict(path=item['directory'].relative_to(self.paths.root).as_posix(),
                            reason='shared_formal_consumer',consumers=consumers))
                    else:
                        blocked.append('android_surviving_formal_or_recovery')
        survivor_fixed={item['fixed']['directory'] for item in survivors if item.get('fixed')}
        survivor_fixed.update(self.paths.root/p for p in fixed)
        # A resume may already have removed every redundant raw. Its absence
        # must not erase the fixed keeper still consumed by surviving history.
        if self.automatic:
            for directory in survivor_fixed:
                relative=directory.relative_to(self.paths.root).as_posix()
                if not any(k['path']==relative for k in keepers):
                    keepers.append(self._tree(directory))
                if directory.parent.name in build_ids:
                    retained.append(dict(path=relative,reason='shared_fixed_consumer',consumers=consumers))
        if self.automatic:
            for path in fixed:
                directory=self.paths.root/path
                keepers.append(self._tree(directory))
                retained.append(dict(path=path,reason='shared_recovery_fixed_consumer',consumers=consumers))
        for directory in {item['fixed']['directory'] for item in retiring if item.get('fixed')}:
            if directory in survivor_fixed:
                relative=directory.relative_to(self.paths.root).as_posix()
                if not any(k['path']==relative for k in keepers):
                    keepers.append(self._tree(directory))
                if not any(r['path']==relative for r in retained):
                    retained.append(dict(path=relative,reason='shared_fixed_consumer',
                        **({'consumers':consumers} if self.automatic else {})))
            else:
                candidates.append(self._tree(directory))
        if self.automatic:
            selected={c['path'] for c in candidates+keepers}
            for build in build_ids:
                for directory in (self.paths.analysis_dir/'android-fixed'/cycle_id/build).glob('*'):
                    if directory.relative_to(self.paths.root).as_posix() not in selected:
                        candidates.append(self._tree(directory))

    def _apply(self,plan,progress):
        """Prepare before discovery invalidation, then journal every quarantine transition."""
        from ioscoverage.lifecycle.mr_retirement_claims import RetirementClaims
        with self._database() as db:
            owner=dict(db.execute('SELECT * FROM cycle_rounds WHERE task_id=?',(plan['task_id'],)).fetchone())
            receipt_inventory=CycleRoundMixin.input_inventory(db,plan['cycle_id'],plan['round_number'])
            if owner['archive_id']!=plan['archive_id'] or owner['revision']!=plan['revision'] or owner['lifecycle']!='archived':
                raise ValueError('lifecycle drift')
        document=self.archives.load(owner)
        if document['receipts']!=receipt_inventory or document['receipts']!=json.loads(owner['cutoff_json']):
            raise ValueError('archive receipt inventory changed')
        if set(self._namespace_entries(plan['cycle_id'],plan['build_ids'],owner))-set(plan['namespace_entries']):
            raise ValueError('new consumer or recovery object appeared after planning')
        verified_keepers=plan['keepers']
        peer_deletions=[]
        if self.automatic:
            claims=RetirementClaims(self,plan['task_id'])
            verified_keepers=[]
            for keeper in plan['keepers']:
                # Only another round's formal/orchestration can end its consumer
                # duty this way. The archive and arbitrary keepers stay mandatory.
                foreign=any(keeper['path'].startswith('analysis/'+engine+'/'+plan['cycle_id']+'/')
                    for engine in ('cycle-coverage','cycle-latest'))
                proof=claims.deletion(keeper) if foreign else None
                if proof:
                    peer_deletions.append(dict(proof,role='released_keeper'))
                else:
                    verified_keepers.append(keeper)
            for candidate in plan['candidates']:
                if progress.get(candidate['path'],{}).get('stage')=='deleted':
                    continue
                proof=claims.deletion(candidate)
                if proof:
                    record=progress.get(candidate['path'],{})
                    quarantine=record.get('quarantine')
                    if quarantine and ((self.paths.root/quarantine).exists() or (self.paths.root/quarantine).is_symlink()):
                        raise ValueError('duplicate isolated candidate remains')
                    progress[candidate['path']]=dict(stage='deleted',peer_task_id=proof['task_id'])
                    peer_deletions.append(dict(proof,role='candidate'))
            if peer_deletions:
                audit={ (p['path'],p['role']):p for p in progress.get('_peer_deletions',[]) }
                audit.update({(p['path'],p['role']):p for p in peer_deletions})
                progress['_peer_deletions']=list(audit.values())
                with self._database(write=True) as db:
                    db.execute('UPDATE retirement_records SET progress_json=? WHERE task_id=?',
                        (canonical(progress),plan['task_id']))
        if self.automatic and document['platform']=='android':
            # A newer round may have published a real shared consumer since an
            # interrupted journal. Reprove its closure before resuming any deletion.
            protected=[]
            blocked=[]
            retiring=[self.paths.root/c['path'] for c in plan['candidates'] if c['path'].startswith('analysis/cycle-coverage/')]
            self._android(plan['cycle_id'],set(plan['build_ids']),retiring,list(plan['candidates']),protected,[],blocked,
                released_build_ids=set(plan['build_ids'])|{p.parent.name for p in retiring})
            targets={c['path'] for c in plan['candidates']}
            if blocked or any(k['path'] in targets for k in protected):
                raise ValueError('new shared consumer retains a journaled dependency')
            verified_keepers=[plan['keepers'][0]]+protected
        recovery_keepers=[]
        recovery_blocked=[]
        if not self.automatic:
            self._recovery_dependencies(plan['cycle_id'],recovery_keepers,recovery_blocked)
        if recovery_blocked or any(keeper not in plan['keepers'] for keeper in recovery_keepers):
            raise ValueError('new failed or recovery dependency appeared after planning')
        with self._database() as db:
            if db.execute("SELECT 1 FROM cycle_analysis_states WHERE status='running' OR (cycle_id=? AND status='queued') LIMIT 1",(plan['task_id'],)).fetchone():
                raise ValueError('analysis obligations appeared')
        # Both online and reviewed offline deletion can release shared consumers.
        # Requeue shared owners durably before either path isolates any candidate.
        RetirementClaims.invalidate_shared_verifications(self,plan,progress)
        aliases={c['path']:c['path'] for c in plan['candidates']}
        aliases.update({value['quarantine']:key for key,value in progress.items()
            if isinstance(value,dict) and value.get('quarantine')})
        def journal(stage,path,quarantine):
            key=aliases.get(path,path)
            aliases[quarantine]=key
            progress[key]=dict(stage=stage,quarantine=quarantine)
            with self._database(write=True) as db:
                db.execute('UPDATE retirement_records SET progress_json=? WHERE task_id=?',(canonical(progress),plan['task_id']))
        keepers=[(Path(k['path']),[tuple(x) for x in k['tree']]) for k in verified_keepers]
        receipt_keepers=[(Path(k['path']),k['size'],k['sha256']) for k in plan.get('receipt_keepers',[])]
        with SecureRuntimeDeletion(self.paths.root,operation_observer=journal) as secure:
            for dependency in keepers:
                secure.verify_tree(*dependency)
            for dependency in receipt_keepers:
                secure.verify_file(*dependency)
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
                    secure.delete_file(path,candidate['size'],candidate['sha256'],retained_trees=keepers,retained_files=receipt_keepers)
                else:
                    tree=[tuple(x) for x in candidate['tree']]
                    if record.get('stage')=='validated':
                        remaining=self.audit._directory_tree_identity(self.paths.root/path)
                        if remaining is None or not set(remaining)<=set(tree):
                            raise ValueError('partially deleted tree drift')
                        tree=remaining
                    secure.verify_tree(path,tree)
                    secure.delete_tree(path,tree,retained_trees=keepers,retained_files=receipt_keepers)
