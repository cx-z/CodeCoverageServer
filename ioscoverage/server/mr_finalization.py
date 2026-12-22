"""Bounded round finalization through the existing MR projection and scheduler owners."""

from ioscoverage.memory.events import observed

import copy
import hashlib
import json
import threading
from types import SimpleNamespace

from ioscoverage.server.mr_coverage_resolver import MergeRequestCoverageResolver
from ioscoverage.server.mr_mark_observer import MRMarkObserver
from ioscoverage.storage.mr_line_marks import MRLineMarkStore
from ioscoverage.storage.mr_archive import MRArchiveStore, POLICY
from ioscoverage.storage.cycle_rounds import canonical
from ioscoverage.storage.reports import CoverageReportStore, CoverageReportError


class MRFinalizer:
    """Called by the serial repository worker, never by an HTTP request."""

    def __init__(self, store, gitlab, scheduler, runtime_lock, synchronizer, projection_slots=None):
        self.store,self.gitlab,self.scheduler,self.runtime_lock,self.synchronizer=store,gitlab,scheduler,runtime_lock,synchronizer
        self.projection_slots=projection_slots
        self.critical_work=threading.Event()
        from ioscoverage.runtime import RuntimePaths
        from ioscoverage.lifecycle.mr_retirement import MRRoundRetirement
        self.retirement=MRRoundRetirement(RuntimePaths.from_root(store.data_dir.parent))

    @observed("mr_final_archive")
    def finalize(self, cycle_id, number, *, cancelled=lambda:False, cancellation_event=None):
        """Blocked obligations retain every dependency; no timeout authorizes publication."""
        # Both maintenance owners accept an Event-like cancellation boundary.
        # Preserve callback callers while the repository worker supplies its actual Event.
        if cancellation_event is None:
            cancellation_event=SimpleNamespace(is_set=cancelled)
        callback=cancelled
        cancelled=lambda: cancellation_event.is_set() or callback()
        if self.runtime_lock is None or self.scheduler is None or cancelled():
            return
        paused=False
        try:
            if not self.runtime_lock.is_acquired or self.runtime_lock.path != (self.store.data_dir.parent/"state"/"server.lock").resolve():
                raise CoverageReportError("runtime_lock_not_owned","Runtime ownership is required")
            self.scheduler.pause_and_wait_idle(cancellation_event=cancellation_event)
            paused=True
            with self.store.reader_gate.drain(cancellation_event), self.store.maintenance_guard(cancellation_event=cancellation_event), self.retirement.critical_section(self.critical_work):
                self._finalize_locked(cycle_id,number,cancelled)
        except Exception as error:
            # Only a bounded code is durable; raw upstream/path errors stay private.
            reason=getattr(error,'code','mr_finalization_failed')
            with self.store._database() as connection:
                connection.execute("UPDATE cycle_rounds SET blocked_reason=? WHERE cycle_id=? AND round_number=? AND lifecycle='finalizing'",
                    (reason[:128],cycle_id,number))
        finally:
            if paused:
                self.scheduler.resume()

    @observed("mr_retirement")
    def retire(self,cycle_id,number,*,cancellation_event=None):
        """Retry independently from GitLab: archived rounds already have a fixed keeper."""
        return self.retirement.run_online(cycle_id,number,self.runtime_lock,self.scheduler,self.store,cancellation_event,self.critical_work)

    def _finalize_locked(self,cycle_id,number,cancelled):
        owner=self.store.get_round(cycle_id,number)
        if owner['lifecycle']!='finalizing' or cancelled():
            return
        scoped=self.store.for_round(cycle_id,number)
        state=scoped.analysis_state_store.get_state(cycle_id)
        if state['status'] in ('queued','running'):
            self.scheduler.notify_persisted(cycle_id)
            raise CoverageReportError('analysis_not_drained','Accepted analysis is not drained')
        with self.store._database() as connection:
            unresolved=[dict(r) for r in connection.execute("SELECT id,build_id,state,analyzable FROM runs WHERE cycle_id=? AND round_number=? AND (state='pending_build' OR analyzable=0 OR COALESCE(error_message,'')!='')",(cycle_id,number))]
            receipts=self.store.input_inventory(connection,cycle_id,number)
        if canonical(receipts)!=owner['cutoff_json']:
            raise CoverageReportError('cutoff_changed','Cutoff inventory differs from accepted input')
        observation=json.loads(owner['observed_json'])
        if not observation.get('page_version') or 'merge_request' not in observation:
            raise CoverageReportError('mr_final_version_unverified','The ended MR version has not been fully verified')
        if state['status']=='succeeded':
            with self.store._database() as connection:
                selected=connection.execute("SELECT id FROM builds WHERE cycle_id=? AND round_number=? AND git_sha=? AND artifact_state='ready' ORDER BY created_at DESC,id DESC LIMIT 1",
                    (cycle_id,number,observation['diff']['head_sha'])).fetchone()
            if selected is None or selected['id']!=state['latest_success_current_build_id']:
                # The old formal is not proof that the final current-input selection passed.
                scoped.analysis_state_store.request_analysis(cycle_id,'mr_finalizing')
                self.scheduler.notify_persisted(cycle_id)
                raise CoverageReportError('analysis_not_drained','Final input readiness certification is queued')
        cycle=scoped.get_cycle(cycle_id)
        current=self.store.get_round(cycle_id)
        if current['round_number']==number:
            live=self.gitlab.fetch(cycle['mr_url'],allow_closed=True)
            version=self.gitlab.fetch_latest_version(cycle['mr_url'])
            if self.observation(live,version)!=observation:
                raise CoverageReportError('mr_version_changed','MR changed during finalization')
        # Closing branches may already be gone. Only exact registered commits are fetched.
        frozen=SimpleNamespace(**observation['merge_request'])
        marks=MRLineMarkStore(self.store.database_path,owner['task_id'])
        observer=MRMarkObserver(marks,self.store.project_registry)
        snapshot=marks.snapshot(cycle_id)
        historical=tuple({row['head_sha'] for row in snapshot[2]}) if snapshot else ()
        self.synchronizer.synchronize(frozen,observed_shas=historical,fixed_only=True)
        observer.observe(cycle_id,observation['page_version'],observation['diff'])
        reason=observer.reconcile(cycle_id,cycle['project'],cancelled)
        mark_snapshot=marks.snapshot(cycle_id)
        version_key=marks.version_key(observation['page_version'])
        mark_unresolved=bool(reason or any(mark['version']!=version_key or mark['head_sha']!=observation['diff']['head_sha'] for mark in mark_snapshot[1]))
        # A fresh resolver guarantees a complete cold pass using the production decision chain.
        client=SimpleNamespace(project_registry=self.store.project_registry,
            fetch=lambda *a,**k:frozen,fetch_latest_version=lambda *a,**k:{'id':observation['page_version'],'diff':observation['diff']})
        reports=CoverageReportStore(self.store.data_dir.parent/'analysis',scoped.analysis_state_store)
        resolver=MergeRequestCoverageResolver(client,scoped,scoped.analysis_state_store,reports,observer)
        if self.projection_slots is not None:
            resolver._projection_slots=self.projection_slots
        projection_error=None
        try:
            view=resolver.resolve_cycle_presentation(cycle_id)
            snapshot=copy.deepcopy(resolver._cycle_presentation_snapshot(cycle_id,view['page_version'],view['presentation_id']))
            if snapshot.get('retryable') or view.get('projection') is None:
                raise CoverageReportError('mr_projection_incomplete','Final MR projection is incomplete')
        except (CoverageReportError,OSError,ValueError,KeyError,TypeError) as error:
            projection_error=getattr(error,'code','mr_projection_invalid')
            view,snapshot=self._unavailable_projection(scoped,cycle,observation,state)
        source_bytes={}
        source_bindings={}
        repository=self.store.project_registry.repository(cycle['project'])
        for file in snapshot['files']:
            raw=repository.source_bytes(observation['diff']['head_sha'],file['repo_relative_path'])
            source_bytes[file['file_id']]=raw
            source_bindings[file['file_id']]={'size':len(raw),'sha256':hashlib.sha256(raw).hexdigest(),'encoding':'utf-8'}
            for line in snapshot['details'][file['file_id']]['lines']:
                line.pop('can_mark_unreachable',None)
        snapshot.pop('mark_identity',None)
        snapshot.pop('_line_state_references',None)
        # Keep the small report origin only. Full formal files and Android Build sources are absent.
        origin={key:value for key,value in (view.get('report') or {}).items()
                if key in ('generation','updated_at','current_build_id','summary','build_diff','coverage_engine','platform','variant','line_policy')}
        archived_at=self.store._utc_now()
        with self.store._database() as connection:
            audits=[dict(row) for row in connection.execute('SELECT * FROM mr_line_marks WHERE cycle_id=? ORDER BY id',(owner['task_id'],))]
        document={'policy':POLICY,'cycle_id':cycle_id,'round_number':number,
            'project':cycle['project'],'platform':self.store.project_definition(cycle['project']).platform,
            'observation':observation,'cutoff_at':owner['cutoff_at'],'cutoff_sha256':hashlib.sha256(owner['cutoff_json'].encode()).hexdigest(),
            'archived_at':archived_at,'receipts':receipts,'sources':source_bindings,'snapshot':snapshot,
            'marks':{'revision':mark_snapshot[0]['revision'],'version':mark_snapshot[0]['version'],'records':audits},
            'analysis_origin':origin or None,'had_successful_report':bool(origin),
            'input_outcome':dict(status='coverage_unavailable' if projection_error else 'completed_with_errors' if unresolved or state['status']=='failed' or mark_unresolved else 'complete',
                projection_error=projection_error,analysis_error=state.get('error_code'),analysis_stage=state.get('error_stage'),
                unprocessed_inputs=[dict(row,outcome='unprocessed_round_ended') for row in unresolved],
                annotation_outcome='unresolved_round_ended' if mark_unresolved else 'complete'),
            'view':{**view,'report':view.get('report'),'can_manage_mr_line_marks':False}}
        # No full Build source/file list is copied through the report reference.
        if document['view']['report'] is not None:
            document['view']['report']={**origin,'summary_api':'/api/v1/cycles/'+cycle_id+'/report'}
        archive_store=MRArchiveStore(reports.analysis_root)
        archive_id=archive_store.publish(owner,document,source_bytes)
        if current['round_number']==number:
            live=self.gitlab.fetch(cycle['mr_url'],allow_closed=True)
            latest=self.gitlab.fetch_latest_version(cycle['mr_url'])
            if self.observation(live,latest)!=observation:
                raise CoverageReportError('mr_version_changed','MR changed before archive commit')
        if cancelled():
            return
        with self.store._database() as connection:
            connection.execute('BEGIN IMMEDIATE')
            latest=connection.execute('SELECT * FROM cycle_rounds WHERE task_id=?',(owner['task_id'],)).fetchone()
            if latest['revision']!=owner['revision'] or latest['lifecycle']!='finalizing':
                raise CoverageReportError('lifecycle_changed','Lifecycle changed during archive publication')
            if canonical(self.store.input_inventory(connection,cycle_id,number))!=owner['cutoff_json']:
                raise CoverageReportError('cutoff_changed','Cutoff changed during archive publication')
            actual=connection.execute('SELECT revision FROM mr_mark_state WHERE cycle_id=?',(owner['task_id'],)).fetchone()
            if actual[0]!=mark_snapshot[0]['revision'] or scoped.analysis_state_store.get_state(cycle_id)!=state:
                raise CoverageReportError('archive_inputs_changed','Analysis or annotation revision changed')
            connection.execute("UPDATE cycle_rounds SET lifecycle='archived',revision=revision+1,archive_id=?,archived_at=?,blocked_reason=NULL WHERE task_id=?",
                (archive_id,archived_at,owner['task_id']))
            connection.execute("UPDATE coverage_cycles SET status='archived' WHERE id=? AND current_round=?",(cycle_id,number))

    def _unavailable_projection(self,scoped,cycle,observation,state):
        """Use the existing fixed-diff projector without failed evidence or invented hits."""
        from ioscoverage.analysis.mr_presentation import MergeRequestPresentation,counts
        repository=self.store.project_registry.repository(cycle['project'])
        snapshot=MergeRequestPresentation(repository,self.store.project_definition(cycle['project']),scoped).project(
            cycle['id'],observation['diff'],[])
        if snapshot.get('retryable'):
            raise CoverageReportError('mr_final_source_unavailable','Final fixed diff/source is unavailable')
        all_lines=[]
        for file in snapshot['files']:
            detail=snapshot['details'][file['file_id']]
            for line in detail['lines']:
                line.update(state='unknown',reason='final_coverage_unavailable',coverage_source='none')
            file.update(counts(detail['lines'],coverage_available=False))
            all_lines.extend(detail['lines'])
        snapshot.update(summary={**snapshot['summary'],**counts(all_lines,coverage_available=False)},
            cycle_id=cycle['id'],round_number=scoped.get_round(cycle['id'])['round_number'],
            generation=state['completed_generation'],strict_match=False)
        mr=MergeRequestCoverageResolver._mr_document(SimpleNamespace(gitlab_client=self.gitlab),SimpleNamespace(**observation['merge_request']))
        view=dict(schema_version=2,status='coverage_unavailable',mr=mr,cycle={'id':cycle['id']},
            analysis=MergeRequestCoverageResolver._analysis_document(self,state),report=None,
            page_version=observation['page_version'],presentation_id=None,can_annotate=False,should_poll=False,
            notice='Final coverage unavailable; failed inputs were not treated as successful coverage.',
            projection={key:copy.deepcopy(snapshot[key]) for key in ('summary','files','strict_match')})
        return view,snapshot

    @staticmethod
    def observation(merge_request,version):
        """A persisted final version retains the original source head and all three refs."""
        diff={key:getattr(merge_request,key) for key in ('base_sha','start_sha','head_sha')}
        if version['diff']!=diff:
            raise CoverageReportError('mr_version_changed','Latest MR diff refs do not match')
        fields=('project','project_display_name','iid','web_url','state','source_branch','target_branch','base_sha','start_sha','head_sha')
        return {'state':merge_request.state,'page_version':version['id'],'diff':diff,
                'merge_request':{key:getattr(merge_request,key) for key in fields}}
