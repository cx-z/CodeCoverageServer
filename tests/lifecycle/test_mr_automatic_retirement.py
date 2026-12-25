"""Normal-service acceptance in disposable SQLite/Git/runtime fixtures."""

import io
import json
import logging
import threading
import time
import unittest
import uuid
from dataclasses import replace
from unittest.mock import patch

from ioscoverage.lifecycle.mr_retirement import MRRoundRetirement
from ioscoverage.lifecycle.secure_delete import SecureRuntimeDeletion
from ioscoverage.server.repository_sync import RepositorySyncService
from ioscoverage.storage.mr_archive import MRArchiveStore
from ioscoverage.storage.coverage_store import CoverageStoreError
from tests.lifecycle import test_mr_final_archive as fixtures


class AutomaticRetirementTests(unittest.TestCase):
    setUp=fixtures.FinalArchiveTests.setUp
    diff=fixtures.FinalArchiveTests.diff
    new_resolver=fixtures.FinalArchiveTests.new_resolver
    register=fixtures.FinalArchiveTests.register
    upload=fixtures.FinalArchiveTests.upload
    close=fixtures.FinalArchiveTests.close
    archive=fixtures.FinalArchiveTests.archive
    formal=fixtures.FinalArchiveTests.formal
    independent=fixtures.FinalArchiveTests.independent

    def service(self):
        service=RepositorySyncService(self.store,self.client,logging.getLogger('automatic-retirement'),interval_seconds=.05)
        service.finalizer=self.finalizer
        return service

    def retire(self):
        return self.finalizer.retire(self.cycle,1)

    def test_worker_attempts_existing_archives_once_per_pass_and_retries_on_next_pass(self):
        """A failed or completed retirement must not close reader admission twice per pass."""
        self.archive()
        service=self.service()
        for error in (None,RuntimeError('retry next sweep')):
            with self.subTest(error=error), patch.object(self.finalizer,'retire',side_effect=error) as retire:
                service._synchronize_cycle(self.cycle,())
                self.assertEqual(retire.call_count,1)
                service._synchronize_cycle(self.cycle,())
                self.assertEqual(retire.call_count,2)

    def test_worker_retires_a_new_archive_in_its_publication_pass(self):
        """Avoiding duplicate existing work still retires a newly finalized round immediately."""
        self.client.merge_request=replace(self.client.merge_request,state='closed')
        service=self.service()
        with patch.object(self.finalizer,'retire') as retire:
            service._synchronize_cycle(self.cycle,())
        self.assertEqual(self.store.get_round(self.cycle)['lifecycle'],'archived')
        retire.assert_called_once_with(self.cycle,1,cancellation_event=service._cancellation)

    def test_complete_round_skips_maintenance_across_sweeps_and_worker_restart(self):
        """A durable result costs only scoped control reads, never another file scan."""
        self.archive()
        self.retire()
        with self.store._database() as db:
            before=tuple(db.execute('SELECT * FROM retirement_records').fetchone())
        with patch.object(self.store,'retirement_status',wraps=self.store.retirement_status) as status, \
             patch.object(self.finalizer,'retire') as retire, \
             patch.object(MRRoundRetirement,'plan') as plan, \
             patch.object(MRRoundRetirement,'_verify_remaining') as verify, \
             patch.object(MRArchiveStore,'load') as load, \
             patch.object(self.store.reader_gate,'drain') as drain, \
             patch.object(self.scheduler,'pause_and_wait_idle') as pause:
            for _ in range(3):
                service=self.service()
                service._synchronize_cycle(self.cycle,())
            self.assertEqual(status.call_count,3)
            for work in (retire,plan,verify,load,drain,pause):
                work.assert_not_called()
        with self.store._database() as db:
            self.assertEqual(tuple(db.execute('SELECT * FROM retirement_records').fetchone()),before)
        # Reopening observation remains live even though the old round is skipped.
        self.client.merge_request=replace(self.client.merge_request,state='opened')
        service=self.service()
        with patch.object(service._synchronizer,'synchronize'), patch.object(self.finalizer,'retire') as retire:
            service._synchronize_cycle(self.cycle,())
        self.assertEqual(self.store.get_round(self.cycle)['round_number'],2)
        retire.assert_not_called()

    def test_only_full_durable_completion_skips_retirement(self):
        """Archived, deleted-only, failed and unreadable journals cannot imply success."""
        self.archive()
        candidate=dict(path='analysis/owned',kind='file',size=1,sha256='a'*64)
        cases=[('pending',None,None,None),
               ('prepared',dict(candidates=[candidate]),{},None),
               ('verification_pending',dict(candidates=[candidate]),
                {'analysis/owned':dict(stage='deleted')},None),
               ('verification_pending',dict(candidates=[]),{'_verification':dict(complete=False)},None),
               ('failed',dict(candidates=[]),{'_verification':dict(complete=True)},'retirement:failure')]
        for expected,plan,progress,reason in cases:
            with self.subTest(state=expected):
                with self.store._database() as db:
                    db.execute('DELETE FROM retirement_records')
                    db.execute('UPDATE cycle_rounds SET blocked_reason=?',(reason,))
                    if plan is not None:
                        db.execute('INSERT INTO retirement_records VALUES(?,?,?)',
                            (self.cycle,json.dumps(plan),json.dumps(progress)))
                self.assertEqual(self.store.retirement_status(self.store.get_round(self.cycle)),expected)
                with patch.object(self.finalizer,'retire') as retire:
                    self.service()._synchronize_cycle(self.cycle,())
                retire.assert_called_once()
        with patch.object(self.store,'retirement_status',side_effect=ValueError('unreadable')), \
             patch('ioscoverage.server.repository_sync.write_log') as log, \
             patch.object(self.finalizer,'retire') as retire:
            self.service()._retire_archived_rounds(self.cycle)
            retire.assert_not_called()
            self.assertEqual(log.call_args.args[1],'mr_retirement_failed')

    def test_many_completed_rounds_only_read_their_own_control_records(self):
        """Larger completed history must not turn polling into filesystem maintenance."""
        self.archive()
        self.retire()
        owner=self.store.get_round(self.cycle)
        with self.store._database() as db:
            columns=list(owner)
            for number in range(2,26):
                row=dict(owner,round_number=number,task_id=str(uuid.uuid4()))
                db.execute('INSERT INTO cycle_rounds('+','.join(columns)+') VALUES('+','.join('?' for _ in columns)+')',
                    tuple(row[c] for c in columns))
                candidates=[dict(path='analysis/round-'+str(number)+'/'+str(i)) for i in range(200)]
                progress={c['path']:dict(stage='deleted') for c in candidates}
                progress['_verification']=dict(complete=True)
                db.execute('INSERT INTO retirement_records VALUES(?,?,?)',
                    (row['task_id'],json.dumps(dict(candidates=candidates)),json.dumps(progress)))
            row=dict(owner,round_number=26,task_id=str(uuid.uuid4()))
            db.execute('INSERT INTO cycle_rounds('+','.join(columns)+') VALUES('+','.join('?' for _ in columns)+')',
                tuple(row[c] for c in columns))
            access=' '.join(str(tuple(r)) for r in db.execute(
                'EXPLAIN QUERY PLAN SELECT progress_json,plan_json FROM retirement_records WHERE task_id=?',
                (self.cycle,)))
            self.assertIn('SEARCH',access)
        queries=[]
        connection=self.store._connection
        def traced():
            db=connection()
            db.set_trace_callback(queries.append)
            return db
        with patch.object(self.store,'_connection',side_effect=traced), \
             patch.object(self.finalizer,'retire') as retire, \
             patch.object(MRArchiveStore,'load') as load, \
             patch.object(MRRoundRetirement,'plan') as plan, \
             patch.object(self.store.reader_gate,'drain') as drain:
            for _ in range(3):
                self.service()._retire_archived_rounds(self.cycle)
            self.assertEqual(retire.call_count,3)
            self.assertTrue(all(call.args==(self.cycle,26) for call in retire.call_args_list))
            for work in (load,plan,drain):
                work.assert_not_called()
        reads=[q for q in queries if q.startswith('SELECT progress_json,plan_json FROM retirement_records')]
        self.assertEqual(len(reads),26*3)
        self.assertTrue(all('WHERE task_id=' in q for q in reads))

    def test_shared_invalidation_targets_consumers_and_survives_a_new_worker(self):
        """Cycle-wide markers cannot rule out recovery dependencies on a released consumer."""
        from ioscoverage.lifecycle.mr_retirement_claims import RetirementClaims
        self.archive()
        self.retire()
        owner=self.store.get_round(self.cycle)
        consumer='analysis/cycle-coverage/'+self.cycle+'/build/consumer'
        tasks=[]
        with self.store._database() as db:
            for number,shared in enumerate(([],[dict(consumers=[dict(relative=consumer+'-unrelated')])],
                    [dict(consumers=[dict(relative=consumer)])],[dict(consumers=[])]),2):
                row=dict(owner,round_number=number,task_id=str(uuid.uuid4()))
                columns=list(row)
                db.execute('INSERT INTO cycle_rounds('+','.join(columns)+') VALUES('+','.join('?' for _ in columns)+')',
                    tuple(row[c] for c in columns))
                db.execute('INSERT INTO retirement_records VALUES(?,?,?)',(row['task_id'],json.dumps(dict(candidates=[])),
                    json.dumps(dict(_verification=dict(complete=True,shared_consumers=shared)))))
                tasks.append(row)
        cleaner=MRRoundRetirement(self.paths,automatic=True)
        plan=dict(cycle_id=self.cycle,task_id=self.cycle,candidates=[dict(path=consumer,kind='tree')])
        RetirementClaims.invalidate_shared_verifications(cleaner,plan,{consumer:dict(stage='deleted')})
        self.assertTrue(all(self.store.retirement_status(row)=='complete' for row in tasks))
        RetirementClaims.invalidate_shared_verifications(cleaner,plan,{})
        self.assertEqual([self.store.retirement_status(row) for row in tasks],
            ['complete','verification_pending','verification_pending','verification_pending'])
        with patch.object(self.finalizer,'retire') as retire:
            self.service()._retire_archived_rounds(self.cycle)
            self.assertEqual([call.args for call in retire.call_args_list],[(self.cycle,3),(self.cycle,4),(self.cycle,5)])

    def stopped(self,build):
        """Representative real producer layouts, including failures before inputs.json exists."""
        paths=[self.paths.analysis_dir/'single-build'/'.failed'/build/'attempt',
               self.paths.analysis_dir/'single-build-diff'/'.failed'/build/'input'/'attempt',
               self.paths.analysis_dir/'cycle-coverage'/'.failed'/self.cycle/build/'attempt',
               self.paths.analysis_dir/'cycle-latest'/'.failed'/self.cycle/'attempt',
               self.paths.analysis_dir/'single-build'/'.staging'/('.'+build+'-interrupted'),
               self.paths.analysis_dir/'single-build-diff'/'.staging'/('.'+build+'-interrupted'),
               self.paths.analysis_dir/'cycle-coverage'/'.staging'/('.'+build+'-interrupted'),
               self.paths.analysis_dir/'cycle-latest'/'.staging'/('.'+self.cycle+'-interrupted')]
        for path in paths:
            path.mkdir(parents=True)
            (path/'commands.json').write_bytes(b'x'*1000)
            if '.failed' in path.parts:
                (path/'failure.json').write_text(json.dumps(dict(cycle_id=self.cycle,build_id=build,error='old_llvm_failure')))
        return paths

    def test_closed_and_merged_worker_automatically_converges_and_reuses_completion_after_restart(self):
        for state in ('closed','merged'):
            with self.subTest(state=state):
                if state=='merged':
                    self.setUp()
                manifest,_,_=self.register()
                self.upload(manifest['build_id'])
                self.formal(manifest['build_id'])
                attempts=self.stopped(manifest['build_id'])
                before=sum(p.stat().st_size for p in self.paths.root.rglob('*') if p.is_file())
                self.client.merge_request=replace(self.client.merge_request,state=state)
                service=self.service()
                service.start()
                try:
                    deadline=time.monotonic()+5
                    while time.monotonic()<deadline and self.store.retirement_status(self.store.get_round(self.cycle))!='complete':
                        time.sleep(.01)
                    self.assertEqual(self.store.retirement_status(self.store.get_round(self.cycle)),'complete')
                finally:
                    service.shutdown()
                self.assertTrue(all(not p.exists() for p in attempts))
                self.assertFalse(list((self.paths.data_dir/'cycles'/self.cycle).rglob('*.profraw')))
                view=self.new_resolver().resolve_cycle_presentation(self.cycle)
                self.assertEqual(view['retirement_status'],'complete')
                self.assertTrue(view['projection']['files'])
                with self.store._database() as db:
                    row=db.execute('SELECT * FROM retirement_records').fetchone()
                proof=json.loads(row['progress_json'])['_verification']
                self.assertTrue(proof['complete'],proof)
                self.assertEqual(proof['categories_bytes']['residual'],0)
                self.assertEqual(proof['residual'],[])
                self.assertTrue(json.loads(row['plan_json'])['attempt_audit'])
                after=sum(p.stat().st_size for p in self.paths.root.rglob('*') if p.is_file())
                self.assertGreater(before,0)
                self.assertGreater(after,0)
                # New worker instance, no GitLab or former discovery cache needed for retirement.
                self.client.error=RuntimeError('offline')
                self.service()._retire_archived_rounds(self.cycle)
                self.assertEqual(self.store.retirement_status(self.store.get_round(self.cycle)),'complete')

    def test_legacy_deleted_ledger_is_not_scope_complete_and_background_removes_missed_attempts(self):
        manifest,_,_=self.register()
        self.upload(manifest['build_id'])
        self.formal(manifest['build_id'])
        self.archive()
        self.lock.release()
        legacy=MRRoundRetirement(self.paths)
        plan=legacy.run(self.cycle,1)
        legacy.run(self.cycle,1,apply=True,expected_plan=plan)
        self.assertEqual(self.store.retirement_status(self.store.get_round(self.cycle)),'verification_pending')
        self.lock.acquire()
        attempts=self.stopped(manifest['build_id'])
        self.service()._retire_archived_rounds(self.cycle)
        self.assertTrue(all(not p.exists() for p in attempts))
        self.assertEqual(self.store.retirement_status(self.store.get_round(self.cycle)),'complete')

    def test_pending_quarantined_and_failed_inputs_have_truthful_terminal_outcomes_and_exact_replay(self):
        unknown=str(uuid.uuid4())
        receipt,_=self.upload(unknown)
        metadata=json.loads((self.paths.data_dir/'cycles'/self.cycle/'runs'/receipt['id']/'metadata.json').read_bytes())
        with self.store._database() as db:
            db.execute("UPDATE runs SET analyzable=0,error_message='quarantined' WHERE id=?",(receipt['id'],))
        self.archive()
        result=self.retire()
        self.assertTrue(result['verification']['complete'])
        document=MRArchiveStore(self.paths.analysis_dir).load(self.store.get_round(self.cycle))
        self.assertEqual(document['input_outcome']['status'],'completed_with_errors')
        self.assertIsNone(document['view']['report'])
        self.assertIsNone(document['snapshot']['summary']['changed_line_coverage_percent'])
        self.assertTrue(self.upload(unknown,metadata)[1])
        with self.assertRaises(CoverageStoreError):
            self.store.save_run(metadata,'0'*64,receipt['id']+'.profraw',io.BytesIO(b'bad'),1024)

    def test_damaged_projection_archives_unknown_null_and_retires_invalid_analysis(self):
        manifest,_,_=self.register()
        self.upload(manifest['build_id'])
        formal=self.formal(manifest['build_id'])
        (formal.cycle_directory/'cumulative-line-coverage.json').write_bytes(b'broken')
        self.archive()
        owner=self.store.get_round(self.cycle)
        document=MRArchiveStore(self.paths.analysis_dir).load(owner)
        self.assertEqual(document['input_outcome']['status'],'coverage_unavailable')
        self.assertIsNone(document['analysis_origin'])
        self.assertIsNone(document['snapshot']['summary']['changed_line_coverage_percent'])
        self.assertTrue(all(row['state']=='unknown' for detail in document['snapshot']['details'].values() for row in detail['lines']))
        self.assertTrue(self.retire()['verification']['complete'])
        self.assertFalse(formal.cycle_directory.exists())
        self.client.error=RuntimeError('no network')
        actual=self.new_resolver().resolve_cycle_presentation(self.cycle)
        self.assertEqual(actual['status'],'coverage_unavailable')
        self.assertEqual(actual['projection']['summary'],document['snapshot']['summary'])

    def test_unattributed_failed_data_remains_visible_and_does_not_mask_residual_scope(self):
        self.archive()
        path=self.paths.analysis_dir/'.failed'/'unattributed'
        path.mkdir(parents=True)
        (path/'commands.json').write_bytes(b'unowned')
        with self.assertRaises(Exception):
            self.retire()
        self.assertTrue(path.exists())
        self.assertEqual(self.store.retirement_status(self.store.get_round(self.cycle)),'failed')
        view=self.new_resolver().resolve_cycle_presentation(self.cycle)
        self.assertNotIn('have retired',view['notice'])
        with self.store._database() as db:
            progress=json.loads(db.execute('SELECT progress_json FROM retirement_records').fetchone()[0])
        self.assertFalse(progress['_verification']['complete'])
        self.assertIn(path.relative_to(self.paths.root).as_posix(),progress['_verification']['unattributed'])

    def test_unowned_unpublished_staging_is_automatically_disposed_after_producer_exclusion(self):
        self.archive()
        path=self.paths.analysis_dir/'single-build-diff'/'.staging'/'unattributed'
        path.mkdir(parents=True)
        (path/'commands.json').write_bytes(b'interrupted before identity publication')
        result=self.retire()
        self.assertTrue(result['verification']['complete'])
        self.assertFalse(path.exists())
        self.assertEqual(result['attempt_audit'][0]['outcome'],'abandoned_unpublished_workspace')

    def test_reopened_round_and_queued_work_survive_old_round_retirement(self):
        manifest,_,_=self.register()
        self.upload(manifest['build_id'])
        self.formal(manifest['build_id'])
        self.archive()
        self.client.merge_request=replace(self.client.merge_request,state='opened')
        current=self.store.observe_mr_lifecycle(self.cycle,self.finalizer.observation(self.client.merge_request,self.client.fetch_latest_version('unused')))
        new,_,_=self.register(confirmation=current['confirmation'])
        self.upload(new['build_id'])
        active_staging=self.paths.analysis_dir/'single-build-diff'/'.staging'/('.'+new['build_id']+'-active')
        active_staging.mkdir(parents=True)
        (active_staging/'commands.json').write_bytes(b'active owner')
        state=self.states.get_state(self.cycle)
        self.assertEqual(state['status'],'queued')
        result=self.retire()
        self.assertTrue(result['verification']['complete'])
        self.assertEqual(self.states.get_state(self.cycle),state)
        self.assertTrue(active_staging.exists())
        self.assertTrue((self.paths.data_dir/'cycles'/self.cycle/'builds'/new['build_id']/'artifacts').exists())
        self.assertEqual(self.new_resolver().resolve_cycle_presentation(self.cycle)['round_number'],2)

    def test_partial_isolation_and_deletion_resume_automatically_with_a_new_owner(self):
        for stage in ('isolating','isolated','validated','deleted'):
            with self.subTest(stage=stage):
                if stage!='isolating':
                    self.setUp()
                manifest,_,_=self.register()
                self.upload(manifest['build_id'])
                self.formal(manifest['build_id'])
                self.archive()
                original=SecureRuntimeDeletion._observe_operation
                stopped=[]
                def interrupt(secure,actual):
                    original(secure,actual)
                    if actual==stage and not stopped:
                        stopped.append(True)
                        raise OSError('simulated process interruption')
                with patch.object(SecureRuntimeDeletion,'_observe_operation',interrupt):
                    with self.assertRaises(Exception):
                        self.retire()
                self.assertTrue(stopped)
                self.finalizer.retirement=MRRoundRetirement(self.paths)
                self.assertTrue(self.retire()['verification']['complete'])
                self.assertEqual(self.store.retirement_status(self.store.get_round(self.cycle)),'complete')

    def test_durable_receipt_without_http_notification_is_drained_without_a_new_generation(self):
        from types import SimpleNamespace
        from ioscoverage.analysis.orchestrator import CycleAnalysisOrchestrationError
        def fail(*args,**kwargs):
            raise CycleAnalysisOrchestrationError('single_build','fixture_unprocessable','stopped fixture input')
        self.scheduler.orchestrator_factory=lambda:SimpleNamespace(analyze=fail)
        self.scheduler.start()
        self.addCleanup(lambda:self.scheduler.shutdown(timeout=5))
        manifest,_,_=self.register()
        self.upload(manifest['build_id'])  # Storage committed; deliberately omit HTTP notify.
        self.assertEqual(list(self.scheduler._queue),[])
        self.close()
        self.finalizer.finalize(self.cycle,1)
        deadline=time.monotonic()+5
        while time.monotonic()<deadline and self.states.get_state(self.cycle)['status']!='failed':
            time.sleep(.01)
        state=self.states.get_state(self.cycle)
        self.assertEqual((state['requested_generation'],state['completed_generation']),(1,1))
        self.assertEqual(state['error_code'],'fixture_unprocessable')
        self.finalizer.finalize(self.cycle,1)
        self.assertEqual(self.store.get_round(self.cycle)['lifecycle'],'archived')
        self.assertTrue(self.retire()['verification']['complete'])

    def test_repository_repair_wait_releases_request_lease_and_rechecks_after_maintenance(self):
        self.archive()
        service=self.service()
        entered=threading.Event()
        retiring=threading.Event()
        repaired=threading.Event()
        errors=[]
        original=service._retire_archived_rounds
        def retire(cycle,attempted=None):
            retiring.set()
            return original(cycle,attempted)
        def request():
            try:
                with self.store.reader_gate.read():
                    entered.set()
                    self.assertTrue(retiring.wait(3))
                    service.ensure_cycle(self.cycle,(self.git.a,))
                    repaired.set()
            except Exception as error:
                errors.append(error)
        caller=threading.Thread(target=request)
        caller.start()
        self.assertTrue(entered.wait(2))
        with patch.object(service,'_retire_archived_rounds',retire),patch.object(service._synchronizer,'synchronize'):
            service.start()
            try:
                self.assertTrue(repaired.wait(5),'repository worker and request reader lease deadlocked')
            finally:
                service.shutdown()
                caller.join(5)
        self.assertFalse(errors,errors)

    def test_shutdown_keeps_the_owner_until_guarded_deletion_finishes(self):
        manifest,_,_=self.register()
        self.upload(manifest['build_id'])
        self.formal(manifest['build_id'])
        self.archive()
        service=self.service()
        entered=threading.Event()
        release=threading.Event()
        stopped=threading.Event()
        errors=[]
        original=SecureRuntimeDeletion.delete_file
        def deletion(secure,*args,**kwargs):
            entered.set()
            release.wait(5)
            return original(secure,*args,**kwargs)
        def shutdown():
            try:
                service.shutdown()
            except Exception as error:
                errors.append(error)
            finally:
                stopped.set()
        with patch.object(SecureRuntimeDeletion,'delete_file',deletion),patch('ioscoverage.server.repository_sync.REPOSITORY_SHUTDOWN_SECONDS',.02):
            service.start()
            try:
                self.assertTrue(entered.wait(3))
                stopper=threading.Thread(target=shutdown)
                stopper.start()
                self.assertFalse(stopped.wait(.1),'shutdown abandoned a live deletion owner')
                self.assertTrue(self.finalizer.critical_work.is_set())
            finally:
                release.set()
                service.shutdown()
            stopper.join(5)
        self.assertFalse(errors,errors)
        self.assertTrue(stopped.is_set())
        self.assertFalse(self.finalizer.critical_work.is_set())
        self.assertEqual(self.store.retirement_status(self.store.get_round(self.cycle)),'complete')

    def test_reader_barrier_waits_for_started_consumers_and_queues_new_consumers(self):
        manifest,_,_=self.register()
        self.upload(manifest['build_id'])
        self.formal(manifest['build_id'])
        self.archive()
        entered=threading.Event()
        release=threading.Event()
        deleted=threading.Event()
        errors=[]
        path=self.paths.data_dir/'cycles'/self.cycle/'builds'/manifest['build_id']/'artifacts'
        def reader():
            with self.store.reader_gate.read():
                with self.store.reader_gate.read():
                    entered.set()
                    release.wait(5)
                    self.assertTrue(path.exists())
        def retire():
            try:
                self.retire()
                deleted.set()
            except Exception as error:
                errors.append(error)
        old=threading.Thread(target=reader)
        old.start()
        self.assertTrue(entered.wait(2))
        worker=threading.Thread(target=retire)
        worker.start()
        self.assertFalse(deleted.wait(.1))
        release.set()
        old.join(5)
        worker.join(5)
        self.assertFalse(errors,errors)
        self.assertTrue(deleted.is_set())
