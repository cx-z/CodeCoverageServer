"""Real Android formal/raw/fixed closure through the MR retirement branch."""

import json
import unittest

from ioscoverage.lifecycle.mr_retirement import MRRoundRetirement
from ioscoverage.storage.android_formal_contract import FIXED_FORMAT
from ioscoverage.storage.reports import CoverageReportStore
from tests.lifecycle import test_android_shared_fixed as fixtures


class AndroidMRRetirementTests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixtures.AndroidSharedFixedTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.f=self.fixture.f
        self.cleaner=MRRoundRetirement(self.f.paths)

    def candidates(self,retiring):
        candidates,keepers,retained,blocked=[],[],[],[]
        self.cleaner._android(self.f.cycle,{self.f.build},retiring,candidates,keepers,retained,blocked)
        return candidates,keepers,retained,blocked

    def test_surviving_formal_protects_current_raw_and_shared_fixed(self):
        directory,_=self.fixture.publisher.formal(self.f.new)
        candidates,keepers,retained,blocked=self.candidates([])
        self.assertIn('android_surviving_formal_or_recovery',blocked)
        self.assertIn(self.f.new.relative_to(self.f.paths.root).as_posix(),[p['path'] for p in keepers])
        self.assertNotIn(self.fixture.fixed['directory'].relative_to(self.f.paths.root).as_posix(),[p['path'] for p in candidates])
        self.assertEqual(retained[0]['reason'],'shared_fixed_consumer')
        CoverageReportStore(self.f.paths.analysis_dir,None)._load_state(self.f.cycle,self.fixture.publisher.state(directory))

    def test_releasing_all_formals_selects_complete_raw_and_exact_fixed_object(self):
        directory,_=self.fixture.publisher.formal(self.f.new)
        candidates,keepers,retained,blocked=self.candidates({directory})
        self.assertFalse(blocked)
        paths={p['path'] for p in candidates}
        self.assertEqual(paths,{p.relative_to(self.f.paths.root).as_posix() for p in (self.f.old,self.f.new,self.fixture.fixed['directory'])})
        self.assertFalse(keepers)
        self.assertFalse(retained)
        self.assertTrue(all(any(row[0]=='complete.json' for row in p['tree']) for p in candidates))

    def test_unattributed_recovery_directory_blocks_retirement(self):
        unknown=self.f.paths.analysis_dir/'android-build'/self.f.cycle/self.f.build/('d'*64)
        unknown.mkdir()
        _,_,_,blocked=self.candidates([])
        self.assertIn('unknown_android_recovery',blocked)

    def test_external_fixed_damage_never_releases_the_closure(self):
        directory,_=self.fixture.publisher.formal(self.f.new)
        role=self.fixture.fixed['directory']/'source-index.json'
        role.write_bytes(b'corrupt')
        with self.assertRaises(Exception):
            self.candidates({directory})

    def test_automatic_shared_formal_keeps_exact_closure_then_last_consumer_releases_it(self):
        """Use real formal/raw/fixed readers; stopped diagnostic records have no recovery duty."""
        self.cleaner=MRRoundRetirement(self.f.paths,automatic=True)
        directory,inputs=self.fixture.publisher.formal(self.f.new)
        candidates,keepers,retained,blocked=self.candidates([])
        self.assertFalse(blocked)
        raw=self.f.new.relative_to(self.f.paths.root).as_posix()
        entry=next(r for r in retained if r['path']==raw)
        self.assertEqual(entry['reason'],'shared_formal_consumer')
        self.assertTrue(entry['consumers'])
        self.assertNotIn(raw,[p['path'] for p in candidates])
        # Stopped failed inputs may bind the same exact raw/fixed/history, but no
        # request or queued task can resume that attempt after the archive switch.
        failed=self.f.paths.analysis_dir/'.failed'/'stopped-ended-attempt'
        failed.mkdir(parents=True)
        (failed/'inputs.json').write_text(json.dumps(inputs))
        candidates,keepers,retained,blocked=self.candidates({directory})
        self.assertFalse(blocked)
        self.assertFalse(keepers)
        self.assertFalse(retained)
        self.assertEqual({p['path'] for p in candidates},
            {p.relative_to(self.f.paths.root).as_posix() for p in (self.f.old,self.f.new,self.fixture.fixed['directory'])})

    def test_automatic_damaged_ended_raw_is_disposable_but_a_surviving_formal_still_rejects_release(self):
        self.cleaner=MRRoundRetirement(self.f.paths,automatic=True)
        directory,_=self.fixture.publisher.formal(self.f.new)
        (self.fixture.fixed['directory']/'source-index.json').write_bytes(b'corrupt')
        with self.assertRaises(Exception):
            self.candidates([])
        candidates,keepers,retained,blocked=self.candidates({directory})
        self.assertFalse(blocked)
        self.assertFalse(keepers)
        self.assertFalse(retained)
        self.assertEqual({p['path'] for p in candidates},
            {p.relative_to(self.f.paths.root).as_posix() for p in (self.f.old,self.f.new,self.fixture.fixed['directory'])})

    def test_online_interruption_reopen_new_evidence_preserves_shared_history_until_last_round_ends(self):
        """Real SQLite/archives, raw/fixed/formal readers and online deletion; fixture receipts only."""
        self._online_cross_round_recovery(interleaved=False)

    def test_new_round_retires_while_old_journal_waits_for_transient_failure(self):
        self._online_cross_round_recovery(interleaved=True)

    def test_offline_consumer_retirement_requeues_completed_shared_history(self):
        """Reviewed offline apply must wake shared owners before workers resume."""
        self._online_cross_round_recovery(interleaved=False,release='offline')

    def test_recovery_consumer_release_with_unrelated_formal_markers_requeues_history(self):
        """Cycle-wide formal markers do not exhaust the actual recovery consumers."""
        self._online_cross_round_recovery(interleaved=False,release='recovery')

    def _online_cross_round_recovery(self, *, interleaved, release='online'):
        """Keep real Android shared closures across both possible retirement orders."""
        import uuid
        from dataclasses import replace
        from unittest.mock import patch
        from ioscoverage.analysis.android.publication import identity, file_identity, write
        from ioscoverage.analysis.mr_presentation import counts
        from ioscoverage.analysis.scheduler import AnalysisScheduler
        from ioscoverage.lifecycle.runtime_lock import RuntimeProcessLock
        from ioscoverage.lifecycle.secure_delete import SecureRuntimeDeletion
        from ioscoverage.projects import ProjectRegistry
        from ioscoverage.storage.coverage_store import CoverageStore
        from ioscoverage.storage.cycle_rounds import canonical
        from ioscoverage.storage.mr_archive import MRArchiveStore, POLICY
        from tests.analysis import test_mr_presentation as git_fixtures
        from tests.helpers import project_registry

        git=git_fixtures.MRPresentationTests()
        git.setUp()
        self.addCleanup(git.tearDown)
        definition=replace(project_registry(git.root).projects[0],platform='android',coverage_engine='jacoco',
            allowed_bundle_ids=(),allowed_application_ids=('fixture',))
        store=CoverageStore(self.f.paths.database,self.f.paths.data_dir,ProjectRegistry((definition,)),None)
        cycle=self.f.cycle
        with store._database() as db:
            db.execute("INSERT INTO coverage_cycles(id,schema_version,project,mr_iid,mr_url,target_branch,base_sha,head_sha,status,created_at,updated_at) VALUES(?,1,?,'18',?,'main',?,?,'active',?,?)",
                (cycle,definition.project,'https://git.example.test/mobile/ExampleApp/-/merge_requests/18','b'*40,'a'*40,store._utc_now(),store._utc_now()))

        def insert_build(build,number):
            manifest=json.loads((self.f.paths.data_dir/'cycles'/cycle/'builds'/build/'manifest.json').read_bytes())
            with store._database() as db:
                store._insert_android_build(db,manifest,identity(manifest),canonical(manifest),0,number)
            return manifest

        insert_build(self.f.build,1)
        with store._database() as db:
            for run in self.f.snapshot['runs']:
                meta=(self.f.paths.data_dir/'cycles'/cycle/'runs'/run['id']/'metadata.json').read_text()
                db.execute("INSERT INTO runs(id,cycle_id,build_id,schema_version,device_id,process_id,launch_id,captured_at,received_at,metadata_sha256,metadata_json,payload_sha256,payload_size,state,analyzable,round_number) VALUES(?,?,?,2,'fixture','fixture','fixture',?,?,?,?,?,?,'uploaded',1,1)",
                    (run['id'],cycle,self.f.build,store._utc_now(),store._utc_now(),run['metadata_sha256'],meta,run['payload_sha256'],run['payload_size']))
        observation=dict(state='merged',page_version='1',diff=dict(base_sha='b'*40,start_sha='b'*40,head_sha='a'*40))
        def archive(number):
            owner=store.observe_mr_lifecycle(cycle,observation)
            document=dict(policy=POLICY,cycle_id=cycle,round_number=number,project=definition.project,platform='android',
                observation=observation,receipts=json.loads(owner['cutoff_json']),sources={},
                snapshot=dict(files=[],details={},summary=counts([],coverage_available=False),retryable=False),
                view=dict(mr=dict(diff=observation['diff']),page_version='1',report=None))
            digest=MRArchiveStore(self.f.paths.analysis_dir).publish(owner,document,{})
            with store._database() as db:
                db.execute("UPDATE cycle_rounds SET lifecycle='archived',archive_id=?,revision=revision+1 WHERE task_id=?",(digest,owner['task_id']))
            return store.get_round(cycle,number)

        archive(1)
        current=store.observe_mr_lifecycle(cycle,{**observation,'state':'opened'})
        old_build=self.f.build
        old_raw=self.f.new
        new_build=str(uuid.uuid4())
        manifest=json.loads((self.f.paths.data_dir/'cycles'/cycle/'builds'/old_build/'manifest.json').read_bytes())
        manifest['build_id']=new_build
        directory=self.f.paths.data_dir/'cycles'/cycle/'builds'/new_build
        directory.mkdir(parents=True)
        write(directory/'manifest.json',manifest)
        insert_build(new_build,current['round_number'])
        new_inputs=json.loads((old_raw/'inputs.json').read_bytes())
        new_inputs.update(build_id=new_build,manifest_sha256=identity(manifest),
            runs=[dict(r,id=str(uuid.uuid4()),build_id=new_build) for r in new_inputs['runs']])
        self.f.build=new_build
        new_raw=self.f.publish(new_inputs)
        history=[dict(build_id=old_build,git_sha='a'*40,input_sha=old_raw.name,completion_sha=file_identity(old_raw/'complete.json')['sha256'])]
        formal,formal_inputs=self.fixture.publisher.formal(new_raw,history)
        failed=None
        if release=='recovery':
            import shutil
            failed=self.f.paths.analysis_dir/'.failed'/'round-two-recovery'
            failed.mkdir(parents=True)
            write(failed/'inputs.json',formal_inputs)
            shutil.rmtree(formal)
            shutil.rmtree(self.f.paths.analysis_dir/'cycle-latest'/cycle/formal.name)
            archive(2)
            third=store.observe_mr_lifecycle(cycle,{**observation,'state':'opened'})
            third_build=str(uuid.uuid4())
            third_manifest={**manifest,'build_id':third_build}
            third_directory=self.f.paths.data_dir/'cycles'/cycle/'builds'/third_build
            third_directory.mkdir(parents=True)
            write(third_directory/'manifest.json',third_manifest)
            insert_build(third_build,third['round_number'])
            third_inputs={**new_inputs,'build_id':third_build,'manifest_sha256':identity(third_manifest),
                'runs':[dict(r,id=str(uuid.uuid4()),build_id=third_build) for r in new_inputs['runs']]}
            self.f.build=third_build
            third_raw=self.f.publish(third_inputs)
            # This formal report has no history dependency on the old Build.
            formal,_=self.fixture.publisher.formal(third_raw)
        before=self.fixture.store._load_state(cycle,self.fixture.publisher.state(formal))
        scheduler=AnalysisScheduler(store.analysis_state_store,lambda:None)
        cleaner=MRRoundRetirement(self.f.paths)
        original=SecureRuntimeDeletion._observe_operation
        interrupted=[]
        def interrupt(secure,stage):
            original(secure,stage)
            if stage=='validated' and not interrupted:
                interrupted.append(True)
                raise OSError('stopped old-round deletion')
        with RuntimeProcessLock(self.f.paths.server_lock) as lease:
            with patch.object(SecureRuntimeDeletion,'_observe_operation',interrupt):
                with self.assertRaises(Exception):
                    cleaner.run_online(cycle,1,lease,scheduler,store)
            self.assertTrue(interrupted)
            later={**new_inputs,'engine':{**new_inputs['engine'],'later_publication':True}}
            later_raw=self.f.publish(later)
            if interleaved:
                import logging
                from ioscoverage.server.mr_finalization import MRFinalizer
                from ioscoverage.server.repository_sync import RepositorySyncService
                archive(2)
                apply=MRRoundRetirement._apply
                def transient(retirement,plan,progress):
                    if plan['round_number']==1:
                        raise OSError('temporary old-round read failure')
                    return apply(retirement,plan,progress)
                service=RepositorySyncService(store,None,logging.getLogger('android-cross-round'))
                service.finalizer=MRFinalizer(store,None,scheduler,lease,None)
                with patch.object(MRRoundRetirement,'_apply',transient):
                    service._retire_archived_rounds(cycle)
                self.assertEqual(store.retirement_status(store.get_round(cycle,2)),'complete')
                service.finalizer=MRFinalizer(store,None,scheduler,lease,None)
                for _ in range(2):
                    service._retire_archived_rounds(cycle)
                for number in (1,2):
                    owner=store.get_round(cycle,number)
                    self.assertEqual(store.retirement_status(owner),'complete',owner['blocked_reason'])
                    self.assertIsNone(MRArchiveStore(self.f.paths.analysis_dir).load(owner)['view']['report'])
                self.assertFalse(old_raw.exists())
                self.assertFalse(self.fixture.fixed['directory'].exists())
                self.assertFalse(formal.exists())
                self.assertFalse(later_raw.exists())
                with store._database() as db:
                    plans=[json.loads(r[0]) for r in db.execute('SELECT plan_json FROM retirement_records')]
                    progress=[json.loads(r[0]) for r in db.execute('SELECT progress_json FROM retirement_records')]
                claimed=[c['path'] for plan in plans for c in plan['candidates']]
                self.assertEqual(len(claimed),len(set(claimed)))
                self.assertTrue(all(p['_verification']['categories_bytes']['shared']==0 for p in progress))
                return
            result=MRRoundRetirement(self.f.paths).run_online(cycle,1,lease,scheduler,store)
            self.assertTrue(result['verification']['complete'])
            self.assertGreater(result['verification']['categories_bytes']['shared'],0)
            self.assertTrue(old_raw.exists())
            self.assertTrue(later_raw.exists())
            self.assertEqual(self.fixture.store._load_state(cycle,self.fixture.publisher.state(formal)),before)
            if release=='recovery':
                self.assertTrue(failed.exists())
                shared=result['verification']['shared_consumers']
                self.assertTrue(shared)
                self.assertTrue(all(entry['consumers'] for entry in shared))
            else:
                archive(2)
            import logging
            from ioscoverage.server.mr_finalization import MRFinalizer
            from ioscoverage.server.repository_sync import RepositorySyncService
            service=RepositorySyncService(store,None,logging.getLogger('android-shared-release'))
            service.finalizer=MRFinalizer(store,None,scheduler,lease,None)
            if release=='offline':
                lease.release()
                try:
                    offline=MRRoundRetirement(self.f.paths)
                    plan=offline.run(cycle,2)
                    self.assertFalse(plan['blocked'])
                    self.assertEqual(store.retirement_status(store.get_round(cycle,1)),'complete')
                    with patch.object(SecureRuntimeDeletion,'_observe_operation',interrupt):
                        interrupted.clear()
                        with self.assertRaises(Exception):
                            offline.run(cycle,2,apply=True,expected_plan=plan)
                    self.assertTrue(interrupted)
                    self.assertEqual(store.retirement_status(store.get_round(cycle,1)),'verification_pending')
                    self.assertTrue(offline.run(cycle,2,apply=True,expected_plan=plan)['journal_completed'])
                finally:
                    lease.acquire()
            elif release=='recovery':
                with patch.object(service.finalizer,'retire',wraps=service.finalizer.retire) as retire:
                    service._retire_archived_rounds(cycle)
                    # The old owner starts complete; the second round releases recovery.
                    self.assertEqual([call.args for call in retire.call_args_list],[(cycle,2)])
                self.assertFalse(failed.exists())
                self.assertTrue(old_raw.exists())
            else:
                # Persist invalidation before isolation, including interrupted deletion.
                with patch.object(SecureRuntimeDeletion,'_observe_operation',interrupt):
                    interrupted.clear()
                    service._retire_archived_rounds(cycle)
                self.assertTrue(interrupted)
            self.assertEqual(store.retirement_status(store.get_round(cycle,1)),'verification_pending')
            service.finalizer=MRFinalizer(store,None,scheduler,lease,None)
            for _ in range(3):
                service._retire_archived_rounds(cycle)
            for number in (1,2):
                self.assertEqual(store.retirement_status(store.get_round(cycle,number)),'complete')
            with store._database() as db:
                progress=[json.loads(r[0]) for r in db.execute('SELECT progress_json FROM retirement_records')]
            self.assertTrue(all(p['_verification']['categories_bytes']['shared']==0 for p in progress))
            with patch.object(service.finalizer,'retire') as retire:
                service._retire_archived_rounds(cycle)
                retire.assert_not_called()
        self.assertFalse(old_raw.exists())
        self.assertFalse(self.fixture.fixed['directory'].exists())
        if release=='recovery':
            self.assertEqual(self.fixture.store._load_state(cycle,self.fixture.publisher.state(formal)),before)
            self.assertTrue(third_raw.exists())
        else:
            self.assertFalse(formal.exists())
        self.assertFalse(later_raw.exists())
