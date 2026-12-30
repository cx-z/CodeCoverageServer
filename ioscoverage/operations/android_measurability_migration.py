"""Explicit plan/apply/verify for Android classification, isolated from server imports."""

import copy
import json
import os
from pathlib import Path
import shutil
import sqlite3
import uuid
from datetime import datetime, timezone
from zipfile import ZipFile
from types import SimpleNamespace
from contextlib import closing

from ioscoverage.analysis.android.publication import identity, file_identity, encoded, sync
from ioscoverage.analysis.android.measurability import create
from ioscoverage.analysis.android import toolchain
from ioscoverage.analysis.process_orchestrator import ProcessCycleAnalysisOrchestrator
from ioscoverage.analysis.orchestrator import CycleAnalysisOrchestrationError
from ioscoverage.storage.android_bundle import validate_bundle
from ioscoverage.storage.android_evidence import references, load
from ioscoverage.storage.android_measurability import publish_context, bind_build, publish_head, build_context
from ioscoverage.storage.analysis_state import AnalysisStateStore
from ioscoverage.storage.reports import CoverageReportStore
from ioscoverage.projects import ProjectRegistry
from ioscoverage.lifecycle.runtime_lock import RuntimeProcessLock
from .android_measurability_reuse import reusable_engine, seed

FORMAT = 'android-measurability-migration/1'


def durable(path, document):
    """Journal with owner-only atomic replacement; never rewrite an evidence object."""
    path = Path(path)
    temporary = path.with_name('.'+path.name+'.staging')
    with temporary.open('wb') as output:
        os.chmod(temporary,0o600)
        output.write(encoded(document)+b'\n');output.flush();os.fsync(output.fileno())
    os.replace(temporary,path);sync(path.parent)


def _database(paths):
    from ioscoverage.storage.database import readonly_database
    return readonly_database(paths.database)


def _snapshot(paths, registry, *, allow_interrupted=False):
    """Limit enumeration to registered Android rounds that still own live inputs."""
    with _database(paths) as db:
        db.execute('BEGIN')
        cycles = []
        for row in db.execute("SELECT c.*,r.round_number,r.task_id,r.lifecycle,r.head_sha AS round_head FROM coverage_cycles c JOIN cycle_rounds r ON r.cycle_id=c.id WHERE r.lifecycle<>'archived' ORDER BY c.id,r.round_number"):
            definition = registry.require(row['project'])
            if definition.platform != 'android': continue
            cycle = dict(row)
            if cycle['lifecycle'] != 'active' or cycle['round_number'] != cycle['current_round']:
                cycle['head_sha'] = cycle['round_head']
            builds = [dict(b) for b in db.execute('SELECT * FROM builds WHERE cycle_id=? AND round_number=? ORDER BY id',(row['id'],row['round_number']))]
            runs = [dict(r) for r in db.execute('SELECT * FROM runs WHERE cycle_id=? AND round_number=? ORDER BY id',(row['id'],row['round_number']))]
            state = db.execute('SELECT * FROM cycle_analysis_states WHERE cycle_id=?',(row['task_id'],)).fetchone()
            if state is not None and state['status'] == 'running' and not allow_interrupted:
                raise ValueError('an active analysis must drain before migration planning')
            cycles.append(dict(cycle=cycle,builds=builds,runs=runs))
        return cycles


def _run_inputs(snapshot, build):
    fields = ('id','build_id','cycle_id','metadata_sha256','payload_size','payload_sha256')
    return [{key:r[key] for key in fields} for r in snapshot['runs'] if
        r['build_id'] == build['id'] and r['state'] == 'uploaded' and r['analyzable'] and not r['error_message']]


class Migration:
    """One offline runtime owner, with durable progress and unchanged input receipts."""

    def __init__(self, deployment, work):
        self.deployment = deployment
        self.paths = deployment.runtime_paths
        self.work = Path(work).resolve()
        self.registry = ProjectRegistry.load(self.paths.projects_file)
        deployment.validate_registry(self.registry)
        self.store = CoverageReportStore(self.paths.analysis_dir,None)

    def plan(self, model_paths=()):
        """Validate old closures and budget before any service shutdown or mutation."""
        self.work.mkdir(mode=0o700,parents=True,exist_ok=False)
        os.chmod(self.work,0o700)
        snapshots = _snapshot(self.paths,self.registry)
        models = [json.loads(Path(p).read_bytes()) for p in model_paths]
        engine = toolchain.load(self.paths.root)[2]
        objects, originals = [], {}
        for snapshot in snapshots:
            cycle = snapshot['cycle'];definition = self.registry.require(cycle['project'])
            repository = self.registry.repository(cycle['project'])
            old_refs = references(self.paths.analysis_dir,cycle['id'],{b['id'] for b in snapshot['builds']})
            for build in snapshot['builds']:
                if build['artifact_state'] != 'ready': continue
                manifest = json.loads(build['manifest_json'])
                if identity(manifest) != build['manifest_sha256']: raise ValueError('Build manifest digest differs')
                base = self.paths.data_dir/'cycles'/cycle['id']/'builds'/build['id']
                if (base/'manifest.json').read_bytes()!=encoded(manifest)+b'\n': raise ValueError('stored Build manifest differs')
                originals[str((base/'manifest.json').relative_to(self.paths.root))] = file_identity(base/'manifest.json')
                artifacts = {}
                for role, descriptor in manifest['artifacts'].items():
                    path = base/'artifacts'/descriptor['filename']
                    if file_identity(path) != {k:descriptor[k] for k in ('size','sha256')}:
                        raise ValueError('Build artifact digest differs')
                    artifacts[role] = path
                    originals[str(path.relative_to(self.paths.root))] = file_identity(path)
                # Exact receipt hashes preserve the original trusted Build
                # validation. Do not rerun APK/class/DEX or thousands of Git
                # subprocesses merely because classification is being revised.
                with ZipFile(artifacts['analysis_bundle']) as bundle:
                    index = json.loads(bundle.read('source-index.json'))
                    scope = json.loads(bundle.read('source-scope.json')) if 'source-scope.json' in bundle.namelist() else None
                matching = [m for m in models if m['git_sha']==manifest['git_sha'] and m['variant']==manifest['variant']]
                if len(matching)>1: raise ValueError('multiple migration models match one target')
                if matching:
                    scope = copy.deepcopy(matching[0])
                    if scope['application_id']!=manifest['application_id']: raise ValueError('migration model application differs from Build')
                    if scope['compiler_inputs']: raise ValueError('supplemental model must not claim new compilation')
                    scope['compiler_inputs'] = [{k:s[k] for k in ('source_root_id','module_id','path','sha256')} for s in index['files']]
                document = create(project=definition.project,git_sha=manifest['git_sha'],variant=manifest['variant'],
                    rules=definition.coverage_classification,scope=scope,manifest_sha256=build['manifest_sha256'],
                    repository=repository,source_index=index)
                runs = _run_inputs(snapshot,build)
                candidate = None
                for ref in old_refs:
                    if ref['build_id']!=build['id']: continue
                    directory=self.paths.analysis_dir/'android-build'/cycle['id']/build['id']/ref['input_set_sha256']
                    complete=self.store._load_json(directory/'complete.json')
                    inputs=self.store._load_json(directory/'inputs.json')
                    if file_identity(directory/'inputs.json')!=complete['outputs']['inputs.json'] or identity(inputs)!=ref['input_set_sha256']:
                        raise ValueError('independent discovery input identity differs')
                    if inputs['runs']==runs and inputs['manifest_sha256']==build['manifest_sha256'] and reusable_engine(inputs['engine'],engine):
                        candidate=ref
                        break
                if candidate is not None:
                    proofs=set()
                    checked=load(self.store,cycle['id'],candidate,validated_graphs=proofs)
                    original=self.paths.analysis_dir/'android-build'/cycle['id']/build['id']/candidate['input_set_sha256']
                    from ioscoverage.storage.android_fixed_contract import resolve as resolve_fixed
                    complete=self.store._load_json(original/'complete.json')
                    fixed=resolve_fixed(self.store,original,checked['inputs'],complete['outputs'],validated_graphs=proofs)
                    self._remember(original,originals)
                    if fixed['directory']!=original:self._remember(fixed['directory'],originals)
                    del checked
                objects.append(dict(cycle_id=cycle['id'],round_number=cycle['round_number'],build_id=build['id'],
                    context=document,candidate=candidate,reanalysis_required=bool(runs and candidate is None),
                    unproven=scope is None or not scope['app_inputs_complete']))
            for run in snapshot['runs']:
                if run['state'] != 'uploaded': continue
                base=self.paths.data_dir/'cycles'/cycle['id']/'runs'/run['id']
                payload=base/'payload.exec'
                metadata=json.loads(run['metadata_json'])
                if identity(metadata)!=run['metadata_sha256'] or (base/'metadata.json').read_bytes()!=encoded(metadata)+b'\n':
                    raise ValueError('stored Run metadata differs')
                if file_identity(payload)!=dict(size=run['payload_size'],sha256=run['payload_sha256']):
                    raise ValueError('Run payload digest differs')
                for path in (payload,base/'metadata.json'):
                    originals[str(path.relative_to(self.paths.root))]=file_identity(path)
            with _database(self.paths) as db:
                row=db.execute('SELECT * FROM cycle_analysis_states WHERE cycle_id=?',(cycle['task_id'],)).fetchone()
            if row is not None and row['latest_success_generation'] is not None:
                state=dict(row);state['cycle_id']=cycle['id']
                state['latest_success_summary']=json.loads(state.pop('latest_success_summary_json'))
                reports=CoverageReportStore(self.paths.analysis_dir,SimpleNamespace(get_state=lambda _,value=state:value))
                report=reports.get_report(cycle['id'])
                formal=self.paths.analysis_dir/'cycle-coverage'/cycle['id']/report['current_build_id']/report['cycle_input_set_sha256']
                orchestration=self.paths.analysis_dir/'cycle-latest'/cycle['id']/report['orchestration_input_sha256']
                self._remember(formal,originals);self._remember(orchestration,originals)
                inputs=self.store._load_json(formal/'inputs.json')
                if 'formal_format' in inputs:
                    from ioscoverage.storage.android_formal_contract import validate_history
                    validate_history(self.store,inputs)
                    current=inputs.get('current_raw')
                    if current is not None:
                        self._remember_independent(cycle['id'],current['build_id'],current['input_set_sha256'],
                            current['completion'],originals)
                    for historical in inputs.get('historical_evidence',[]):
                        directory=self.paths.analysis_dir/'android-build'/cycle['id']/historical['build_id']/historical['input_sha']
                        completion=file_identity(directory/'complete.json')
                        if completion['sha256']!=historical['completion_sha']:
                            raise ValueError('formal history completion changed during planning')
                        self._remember_independent(cycle['id'],historical['build_id'],historical['input_sha'],completion,originals)
        total=sum(value['size'] for value in originals.values())
        plan=dict(format=FORMAT,runtime_root=str(self.paths.root),registry_sha256=file_identity(self.paths.projects_file),
            deployment=self.deployment.enabled_platforms and sorted(self.deployment.enabled_platforms),
            snapshots=snapshots,objects=objects,originals=originals,engine=engine,
            budget=dict(original_bytes=total,additional_reserve_bytes=total,
                        free_bytes=shutil.disk_usage(self.paths.root).free,
                        reanalysis_builds=sum(o['reanalysis_required'] for o in objects)),
            created_at=datetime.now(timezone.utc).isoformat())
        plan['plan_sha256']=identity(plan)
        durable(self.work/'plan.json',plan)
        return plan

    def _remember(self,directory,originals):
        """Record complete already-verified original outputs for post-migration comparison."""
        complete=self.store._load_json(directory/'complete.json')
        for name,descriptor in complete['outputs'].items():
            originals[str((directory/name).relative_to(self.paths.root))]=descriptor
        originals[str((directory/'complete.json').relative_to(self.paths.root))]=file_identity(directory/'complete.json')

    def _remember_independent(self,cycle,build,sha,completion,originals):
        """Retain a formal dependency even when newer Runs selected another raw."""
        directory=self.paths.analysis_dir/'android-build'/cycle/build/sha
        if file_identity(directory/'complete.json')!=completion:
            raise ValueError('formal independent completion changed during planning')
        complete=self.store._validate_result_directory(directory,'complete.json','cycle_input_set_sha256',sha)
        inputs=self.store._load_json(directory/'inputs.json')
        if identity(inputs)!=sha:raise ValueError('formal independent input identity differs')
        self._remember(directory,originals)
        from ioscoverage.storage.android_fixed_contract import resolve as resolve_fixed
        fixed=resolve_fixed(self.store,directory,inputs,complete['outputs'])
        if fixed['directory']!=directory:self._remember(fixed['directory'],originals)

    def _load(self):
        plan=json.loads((self.work/'plan.json').read_bytes())
        if plan['format']!=FORMAT or plan['runtime_root']!=str(self.paths.root) or plan['plan_sha256']!=identity({k:v for k,v in plan.items() if k!='plan_sha256'}):
            raise ValueError('migration plan identity differs')
        if plan['registry_sha256']!=file_identity(self.paths.projects_file): raise ValueError('registry changed after plan')
        return plan

    def _originals(self,plan):
        for relative,expected in plan['originals'].items():
            path=self.paths.root/relative
            if path.resolve()!=path or not path.is_relative_to(self.paths.root) or file_identity(path)!=expected:
                raise ValueError('migration original input changed')

    def _backup(self,plan):
        """Publish a complete source-bound backup; never certify a partial copy."""
        destination=self.work/'backup'
        if (destination/'complete.json').exists():
            marker=json.loads((destination/'complete.json').read_bytes())
            if marker['plan_sha256']!=plan['plan_sha256']: raise ValueError('backup ownership differs')
            sources=marker.get('source_outputs')
            if (not isinstance(sources,dict) or set(marker['outputs'])!={'coverage.sqlite3',*sources}
                    or any(marker['outputs'][name]!=value for name,value in sources.items())):
                raise ValueError('migration backup source inventory is incomplete')
            actual={p.relative_to(destination).as_posix():file_identity(p) for p in destination.rglob('*')
                    if p.is_file() and p!=destination/'complete.json'}
            if actual!=marker['outputs']: raise ValueError('migration backup is damaged')
            for relative,expected in marker['outputs'].items():
                if file_identity(destination/relative)!=expected: raise ValueError('migration backup is damaged')
            return
        if destination.exists():
            destination.rename(self.work/('.backup-incomplete-'+uuid.uuid4().hex))
        staging=self.work/('.backup-staging-'+uuid.uuid4().hex)
        staging.mkdir(mode=0o700)
        def inventory():
            result={}
            for directory in ('config','state'):
                for path in (self.paths.root/directory).rglob('*'):
                    if path.name=='server.lock': continue
                    if path.is_symlink(): raise ValueError('backup source contains a symlink')
                    if path.is_file():result[path.relative_to(self.paths.root).as_posix()]=file_identity(path)
            return result
        expected=inventory()
        with _database(self.paths) as source,closing(sqlite3.connect(staging/'coverage.sqlite3')) as target:
            source.backup(target)
            if target.execute('PRAGMA integrity_check').fetchone()[0]!='ok' or target.execute('PRAGMA foreign_key_check').fetchall():
                raise ValueError('migration backup failed SQLite verification')
            if target.execute('PRAGMA journal_mode=DELETE').fetchone()[0]!='delete':
                raise ValueError('migration backup is not a standalone database')
        # macOS SQLite can leave its newly created coordination file after
        # switching this private backup to DELETE mode. It is not backup data.
        for suffix in ('-wal','-shm'):
            sidecar=staging/('coverage.sqlite3'+suffix)
            if sidecar.exists():
                if suffix=='-wal' and sidecar.stat().st_size:
                    raise ValueError('migration backup retains an uncheckpointed journal')
                sidecar.unlink()
        for directory in ('config','state'):
            shutil.copytree(self.paths.root/directory,staging/directory,ignore=shutil.ignore_patterns('server.lock'))
        outputs={p.relative_to(staging).as_posix():file_identity(p) for p in staging.rglob('*') if p.is_file()}
        if inventory()!=expected or {name:value for name,value in outputs.items() if name!='coverage.sqlite3'}!=expected:
            raise ValueError('migration backup source inventory changed or is incomplete')
        for path in staging.rglob('*'):
            if path.is_file():
                with path.open('rb') as stream: os.fsync(stream.fileno())
        for path in sorted((p for p in staging.rglob('*') if p.is_dir()),key=lambda p:len(p.parts),reverse=True):sync(path)
        durable(staging/'complete.json',dict(plan_sha256=plan['plan_sha256'],outputs=outputs,source_outputs=expected))
        sync(staging)
        staging.rename(destination);sync(self.work)

    def apply(self):
        """Offline-only conversion and generation switch; repeat resumes the same plan."""
        plan=self._load()
        with _OfflineLease(self.paths.server_lock) as lease:
            self._originals(plan)
            if _snapshot(self.paths,self.registry,allow_interrupted=True)!=plan['snapshots']:
                raise ValueError('active inputs changed after plan')
            if shutil.disk_usage(self.paths.root).free<plan['budget']['additional_reserve_bytes']:
                raise ValueError('migration disk reserve is insufficient')
            if toolchain.load(self.paths.root)[2]!=plan['engine']:
                raise ValueError('migration tool identity changed after plan')
            self._backup(plan)
            marker=self.paths.state_dir/'android-measurability-migration.json'
            if marker.exists() and json.loads(marker.read_bytes()).get('plan_sha256')!=plan['plan_sha256']:
                raise ValueError('another migration owns the runtime marker')
            durable(marker,dict(format=FORMAT,status='applying',plan_sha256=plan['plan_sha256']))
            progress_path=self.work/'progress.json'
            progress=json.loads(progress_path.read_bytes()) if progress_path.exists() else dict(plan_sha256=plan['plan_sha256'],contexts={},rounds={})
            if progress['plan_sha256']!=plan['plan_sha256']: raise ValueError('migration journal conflict')
            for item in plan['objects']:
                cycle=item['cycle_id'];build=item['build_id'];document=item['context']
                definition=self.registry.require(document['project'])
                reference=publish_context(self.paths.analysis_dir,cycle,document,evidence_database=self.paths.database)
                bind_build(self.paths.analysis_dir,cycle,build,definition.coverage_classification,reference,database_path=self.paths.database)
                publish_head(self.paths.analysis_dir,cycle,document,reference,database_path=self.paths.database)
                snapshot=next(s for s in plan['snapshots'] if s['cycle']['id']==cycle and s['cycle']['round_number']==item['round_number'])
                build_row=next(b for b in snapshot['builds'] if b['id']==build)
                if item['candidate'] is not None:
                    seed(self.store,snapshot['cycle'],build_row,_run_inputs(snapshot,build_row),plan['engine'],document,reference,item['candidate'],database_path=self.paths.database)
                progress['contexts'][build]=dict(status='unproven' if item['unproven'] else 'complete',reference=reference)
                durable(progress_path,progress)
            from ioscoverage.integrations.xcode_artifacts import DEFAULT_DEVELOPER_DIR
            orchestrator=ProcessCycleAnalysisOrchestrator(self.paths.root,self.registry.to_document(),
                DEFAULT_DEVELOPER_DIR if 'ios' in self.deployment.enabled_platforms else None,
                runtime_lock_descriptor=lease.lease_descriptor,enabled_platforms=self.deployment.enabled_platforms)
            lease.orchestrator=orchestrator
            states=AnalysisStateStore(self.paths.database)
            for snapshot in plan['snapshots']:
                cycle=snapshot['cycle'];task=cycle['task_id']
                if progress['rounds'].get(task,{}).get('status') in ('complete','independent_only'): continue
                # A round with no applicable current Build/Run has no formal
                # publication to switch; its future Runs still use bound contexts.
                ready=[b for b in snapshot['builds'] if b['artifact_state']=='ready' and _run_inputs(snapshot,b)]
                if not ready:
                    progress['rounds'][task]=dict(status='no_formal_inputs');durable(progress_path,progress);continue
                state=states.for_task(task)
                current=state.get_state(task)
                previous=progress['rounds'].get(task,{})
                if previous.get('generation')==current.get('latest_success_generation') and previous.get('status')=='claiming':
                    progress['rounds'][task]=dict(status='complete',generation=previous['generation']);durable(progress_path,progress);continue
                if (previous.get('status')=='claiming' and previous.get('generation')==current.get('completed_generation')
                        and current.get('status')=='failed' and current.get('error_stage')=='input_readiness'
                        and current.get('error_code') in ('current_build_not_found','current_build_has_no_analyzable_runs')):
                    progress['rounds'][task]=dict(status='independent_only',generation=previous['generation'],reason=current['error_code'])
                    durable(progress_path,progress);continue
                if current['status']=='running':
                    if previous.get('status')!='claiming' or previous.get('generation')!=current['running_generation']:
                        raise ValueError('unowned interrupted migration generation')
                    generation=current['running_generation']
                else:
                    if current['status']!='queued': current=state.request_analysis(task,'manual_retry')
                    generation=current['requested_generation']
                    progress['rounds'][task]=dict(status='claiming',generation=generation);durable(progress_path,progress)
                    if state.claim(task)!=generation: raise ValueError('migration generation claim differs')
                try:
                    result=orchestrator.analyze(cycle['id'],round_number=cycle['round_number'])
                except CycleAnalysisOrchestrationError as error:
                    if error.stage!='input_readiness' or error.code not in ('current_build_not_found','current_build_has_no_analyzable_runs'):
                        raise
                    # Production has completed every applicable independent
                    # Build before reporting readiness. Preserve the previous
                    # frozen formal report; never select an older package as
                    # today's current Build merely to make migration succeed.
                    state.complete_failure(task,generation,error.stage,error.code,error.message)
                    progress['rounds'][task]=dict(status='independent_only',generation=generation,reason=error.code)
                    durable(progress_path,progress)
                    continue
                from ioscoverage.storage.analysis_paths import relative_result_path
                state.complete_success(task,generation,dict(orchestration_input_sha256=result.orchestration_input_sha256,
                    cycle_input_set_sha256=result.summary['cycle_input_set_sha256'],current_build_id=result.summary['current_build_id'],
                    output_directory=relative_result_path(self.paths.analysis_dir,result.output_directory),summary=result.summary))
                progress['rounds'][task]=dict(status='complete',generation=generation);durable(progress_path,progress)
            self._originals(plan)
            progress['status']='complete';durable(progress_path,progress)
            durable(marker,dict(format=FORMAT,status='applied',plan_sha256=plan['plan_sha256']))
            return progress

    def verify(self):
        """Read back all contexts, immutable originals and any switched formal reports."""
        plan=self._load()
        with RuntimeProcessLock(self.paths.server_lock):
            self._originals(plan)
            progress=json.loads((self.work/'progress.json').read_bytes())
            if progress.get('status')!='complete': raise ValueError('migration has not completed')
            for item in plan['objects']:
                document=item['context'];definition=self.registry.require(document['project'])
                _,reference=build_context(self.paths.analysis_dir,item['cycle_id'],item['build_id'],definition.coverage_classification,
                    project=document['project'],git_sha=document['git_sha'],variant=document['variant'],manifest_sha256=document['manifest_sha256'])
                snapshot=next(s for s in plan['snapshots'] if s['cycle']['id']==item['cycle_id'] and s['cycle']['round_number']==item['round_number'])
                build=next(b for b in snapshot['builds'] if b['id']==item['build_id'])
                runs=_run_inputs(snapshot,build)
                if runs:
                    from ioscoverage.analysis.android.inputs import independent_inputs
                    inputs=independent_inputs(engine=plan['engine'],cycle=snapshot['cycle'],manifest=json.loads(build['manifest_json']),
                        manifest_sha256=build['manifest_sha256'],runs=runs,measurability=reference)
                    sha=identity(inputs)
                    directory=self.paths.analysis_dir/'android-build'/item['cycle_id']/item['build_id']/sha
                    load(self.store,item['cycle_id'],dict(build_id=item['build_id'],input_set_sha256=sha,completion=file_identity(directory/'complete.json')))
            states=AnalysisStateStore(self.paths.database)
            for snapshot in plan['snapshots']:
                if progress['rounds'].get(snapshot['cycle']['task_id'],{}).get('status')=='complete':
                    reports=CoverageReportStore(self.paths.analysis_dir,states.for_task(snapshot['cycle']['task_id']))
                    reports.get_report(snapshot['cycle']['id'])
            result=dict(status='verified',plan_sha256=plan['plan_sha256'],contexts=len(plan['objects']),
                        unproven=sum(o['unproven'] for o in plan['objects']))
            durable(self.work/'verification.json',result)
            durable(self.paths.state_dir/'android-measurability-migration.json',dict(format=FORMAT,status='complete',plan_sha256=plan['plan_sha256']))
            return result


class _OfflineLease:
    """Do not unlock the inherited lease while an owned analysis group is unconfirmed."""
    def __init__(self,path):
        self.lock=RuntimeProcessLock(path)
        self.orchestrator=None

    @property
    def lease_descriptor(self): return self.lock.lease_descriptor

    def __enter__(self):
        self.lock.acquire()
        return self

    def __exit__(self,*error):
        if self.orchestrator is not None and self.orchestrator.has_active_process_group():
            raise RuntimeError('migration retains runtime ownership because an analysis group is unconfirmed')
        self.lock.release()
