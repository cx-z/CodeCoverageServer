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

    def test_closed_and_merged_worker_automatically_converges_and_rechecks_after_restart(self):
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
