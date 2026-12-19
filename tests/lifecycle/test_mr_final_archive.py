"""Isolated lifecycle acceptance with real SQLite, fixed Git, publication and deletion."""

import copy
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ioscoverage.analysis.orchestrator import CycleAnalysisOrchestrator
from ioscoverage.analysis.scheduler import AnalysisScheduler
from ioscoverage.analysis.single_build.analyzer import AnalysisConfiguration
from ioscoverage.analysis.mr_presentation import counts
from ioscoverage.lifecycle.mr_retirement import MRRoundRetirement
from ioscoverage.lifecycle.runtime_lock import RuntimeProcessLock
from ioscoverage.lifecycle.cleanup import RuntimeCleanupError
from ioscoverage.runtime import RuntimePaths
from ioscoverage.server.mr_finalization import MRFinalizer
from ioscoverage.server.mr_coverage_resolver import MergeRequestCoverageResolver
from ioscoverage.server.mr_mark_observer import MRMarkObserver
from ioscoverage.storage.coverage_store import CoverageStore,CoverageStoreError
from ioscoverage.storage.mr_archive import MRArchiveStore
from ioscoverage.storage.mr_line_marks import MRLineMarkStore
from ioscoverage.storage.reports import CoverageReportStore,CoverageReportError
from ioscoverage.storage.build_evidence import BuildEvidenceStore
from tests.analysis import test_mr_presentation as mapping_fixtures
from tests.helpers import project_registry
from tests.server.test_automatic_analysis import FakeArtifactValidator,build_fixture,run_metadata
from tests.server.test_gitlab_coverage_resolver import FakeGitLabClient
from tests.web.test_report_ui import ReportFixture


class FinalArchiveTests(unittest.TestCase):
    def setUp(self):
        self.git=mapping_fixtures.MRPresentationTests()
        self.git.setUp()
        self.addCleanup(self.git.tearDown)
        temporary=tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.paths=RuntimePaths.from_root(Path(temporary.name))
        self.paths.prepare_directories()
        self.registry=project_registry(self.git.root,host='git.example.com',project_path='mobile/example-app')
        self.store=CoverageStore(self.paths.database,self.paths.data_dir,self.registry,FakeArtifactValidator())
        self.client=FakeGitLabClient(self.registry)
        self.client.merge_request=replace(self.client.merge_request,base_sha=self.git.base,start_sha=self.git.base,head_sha=self.git.a)
        self.version='120'
        self.client.fetch_latest_version=lambda url:dict(id=self.version,diff=self.diff())
        self.client.fetch_version_refs=lambda url,version:self.diff() if version==self.version else None
        self.cycle=self.store.create_cycle(dict(schema_version=1,project='ExampleApp',mr_iid='42',mr_url=self.client.merge_request.web_url,
            target_branch='main',base_sha=self.git.base,head_sha=self.git.a))['id']
        self.states=self.store.analysis_state_store
        self.scheduler=AnalysisScheduler(self.states,lambda:None)
        self.lock=RuntimeProcessLock(self.paths.server_lock)
        self.lock.acquire()
        self.addCleanup(self.lock.release)
        self.sync=SimpleNamespace(synchronize=lambda *a,**k:None)
        self.finalizer=MRFinalizer(self.store,self.client,self.scheduler,self.lock,self.sync)
        self.reports=CoverageReportStore(self.paths.analysis_dir,self.states)
        self.marks=MRLineMarkStore(self.paths.database)
        self.resolver=self.new_resolver()

    def diff(self):
        return {key:getattr(self.client.merge_request,key) for key in ('base_sha','start_sha','head_sha')}

    def new_resolver(self):
        return MergeRequestCoverageResolver(self.client,self.store,self.states,self.reports,MRMarkObserver(self.marks,self.registry))

    def register(self,build_id=None,confirmation=None):
        manifest,files=build_fixture(self.cycle,build_id or str(uuid.uuid4()))
        manifest.update(git_sha=self.git.a,target_sha_at_build=self.git.base,merge_base_sha=self.git.base)
        streams={role:(name,io.BytesIO(raw)) for role,(name,raw) in files.items()}
        result=self.store.register_build(manifest,streams,1024,round_confirmation=confirmation)
        return manifest,files,result

    def upload(self,build_id,metadata=None):
        metadata=metadata or run_metadata(self.cycle,build_id)
        return self.store.save_run(metadata,hashlib.sha256(b'raw').hexdigest(),metadata['run_id']+'.profraw',io.BytesIO(b'raw'),1024)

    def close(self,state='closed'):
        self.client.merge_request=replace(self.client.merge_request,state=state)
        observation=self.finalizer.observation(self.client.merge_request,self.client.fetch_latest_version('unused'))
        return self.store.observe_mr_lifecycle(self.cycle,observation)

    def archive(self,state='closed'):
        self.close(state)
        self.finalizer.finalize(self.cycle,1)
        owner=self.store.get_round(self.cycle,1)
        task=self.states.for_task(owner['task_id'])
        state=task.get_state(self.cycle)
        if owner['blocked_reason']=='analysis_not_drained' and state['last_trigger']=='mr_finalizing':
            # Controlled analyzer boundary: the fixture's entire independent set is verified.
            generation=task.claim(self.cycle)
            task.complete_failure(self.cycle,generation,'input_readiness','current_build_not_found','fixture final head has no Build')
            self.finalizer.finalize(self.cycle,1)
            owner=self.store.get_round(self.cycle,1)
        self.assertEqual(owner['lifecycle'],'archived',owner)
        return owner

    def formal(self,build_id):
        """Publish a completion-verified formal fixture using the production report reader."""
        fixture=ReportFixture(self.cycle,build_id,analysis_root=self.paths.analysis_dir)
        self.addCleanup(fixture.close)
        fixture.path='File.swift'
        rows=[fixture._line(i,'covered' if i<6 else 'uncovered',line,'current_build' if i<6 else None)
              for i,line in enumerate(self.git.original.splitlines(),1)]
        summary=json.loads((fixture.cycle_directory/'summary.json').read_bytes())
        totals=counts(rows,coverage_available=True)
        summary.update(changed_line_coverage_percent=totals['changed_line_coverage_percent'],lines={**totals,'deleted_excluded':0,'covered_with_inherited_evidence':0},
            per_file=[dict(repo_relative_path='File.swift',git_status='M',deleted_excluded=0,**totals)])
        fixture._write_json(fixture.cycle_directory/'summary.json',summary)
        fixture._write_json(fixture.cycle_directory/'cumulative-line-coverage.json',dict(lines=rows))
        fixture._refresh_cycle_completion()
        results=json.loads((fixture.orchestration_directory/'results.json').read_bytes())
        results['cycle_coverage_result']['completion']=fixture._identity(fixture.cycle_directory/'complete.json')
        results['cycle_coverage_result']['summary']=fixture._identity(fixture.cycle_directory/'summary.json')
        fixture._write_json(fixture.orchestration_directory/'results.json',results)
        # Retirement verifies ownership independently from report presentation.
        fixture._write_json(fixture.orchestration_directory/'summary.json',dict(status='complete',orchestration_input_sha256=fixture.orchestration_sha,
            completed_at=fixture.report_completed_at,current_build_id=build_id,cycle_id=self.cycle))
        fixture._refresh_orchestration_completion()
        generation=self.states.get_state(self.cycle)['requested_generation']
        if not generation:
            self.states.request_analysis(self.cycle,'manual_retry')
            generation=1
        self.states.claim(self.cycle)
        self.states.complete_success(self.cycle,generation,dict(orchestration_input_sha256=fixture.orchestration_sha,cycle_input_set_sha256=fixture.cycle_sha,
            current_build_id=build_id,output_directory=fixture.orchestration_directory.relative_to(self.paths.analysis_dir).as_posix(),summary=totals))
        return fixture

    def test_closed_and_merged_no_report_preserve_null_semantics_and_restart_cold_read(self):
        for ended in ('closed','merged'):
            with self.subTest(ended=ended):
                if ended=='merged':
                    self.setUp()
                owner=self.archive(ended)
                self.client.error=RuntimeError('network must not be used')
                view=self.new_resolver().resolve_cycle_presentation(self.cycle)
                self.assertEqual(view['status'],'diff_only')
                self.assertIsNone(view['report'])
                self.assertIsNone(view['projection']['summary']['changed_line_coverage_percent'])
                self.assertEqual(view['projection']['summary']['measurable'],0)
                file=view['projection']['files'][0]
                detail=self.new_resolver().resolve_cycle_presentation(self.cycle,view['page_version'],view['presentation_id'],file['file_id'])
                self.assertEqual([r['source_text'] for r in detail['lines']],self.git.original.splitlines())
                command=[sys.executable,'-c','import json,sys; from pathlib import Path; from ioscoverage.storage.mr_archive import MRArchiveStore; q=json.load(sys.stdin); print(json.dumps(MRArchiveStore(Path(q["root"])).load(q["owner"])["snapshot"]))']
                child=subprocess.run(command,input=json.dumps(dict(root=str(self.paths.analysis_dir),owner=owner)),text=True,capture_output=True,check=True)
                self.assertEqual(json.loads(child.stdout)['summary'],view['projection']['summary'])
                with self.assertRaises(CoverageReportError) as caught:
                    self.reports.get_report(self.cycle)
                self.assertEqual(caught.exception.code,'report_retired')

    def test_final_mr_diff_differs_from_formal_complete_rows_marks_and_source_survive_retirement(self):
        manifest,files,_=self.register()
        self.upload(manifest['build_id'])
        formal=self.formal(manifest['build_id'])
        view=self.resolver.resolve_cycle_presentation(self.cycle)
        file=view['projection']['files'][0]
        detail=self.resolver.resolve_cycle_presentation(self.cycle,view['page_version'],view['presentation_id'],file['file_id'])
        eligible=next(row for row in detail['lines'] if row.get('can_mark_unreachable'))
        self.resolver.write_cycle_mark(self.cycle,'test-actor',dict(action='mark',page_version=view['page_version'],presentation_id=view['presentation_id'],file_id=file['file_id'],line=eligible['new_line_number']))
        head=self.git.commit({'File.swift':'intro()\n'+self.git.original.replace('execute_13()','changed_13()')})
        self.version='121'
        self.client.merge_request=replace(self.client.merge_request,head_sha=head)
        expected=self.resolver.resolve_cycle_presentation(self.cycle)
        owner=self.archive()
        archive=MRArchiveStore(self.paths.analysis_dir).load(owner)
        with self.assertRaises(CoverageReportError) as expired:
            self.new_resolver().resolve_cycle_presentation(self.cycle,expected['page_version'],expected['presentation_id'],expected['projection']['files'][0]['file_id'])
        self.assertEqual(expired.exception.code,'presentation_expired')
        self.assertNotEqual(archive['observation']['diff'],archive['analysis_origin']['build_diff'])
        self.assertEqual(archive['snapshot']['summary'],expected['projection']['summary'])
        self.assertEqual(archive['snapshot']['summary']['marked_unreachable'],1)
        self.assertEqual(archive['marks']['records'][0]['created_by'],'test-actor')
        self.assertFalse(any('build_source' in key for key in archive['view']['report']))
        self.lock.release()
        cleaner=MRRoundRetirement(self.paths)
        plan=cleaner.run(self.cycle,1)
        self.assertFalse(plan['blocked'],plan)
        self.assertGreater(plan['logical_bytes'],0)
        result=cleaner.run(self.cycle,1,apply=True,expected_plan=plan)
        self.assertTrue(result['journal_completed'])
        self.assertFalse(formal.orchestration_directory.exists())
        self.client.error=RuntimeError('offline')
        actual=self.new_resolver().resolve_cycle_presentation(self.cycle)
        self.assertEqual(actual['projection']['summary'],expected['projection']['summary'])
        self.assertEqual(actual['projection']['files'],expected['projection']['files'])
        self.assertEqual(self.register(manifest['build_id'])[2][1],True)
        # Every replay stream is verified even though all large inputs are now absent.
        with self.assertRaises(CoverageStoreError):
            self.store.register_build(manifest,{role:(name,io.BytesIO(b'wrong')) for role,(name,raw) in files.items()},1024)
        self.assertEqual(self.states.get_state(self.cycle)['latest_success_generation'],1)
        with self.assertRaises(CoverageReportError):
            self.new_resolver().write_cycle_mark(self.cycle,'test-actor',{})

    def test_pending_and_failed_work_end_truthfully_but_queued_work_must_drain(self):
        unknown=str(uuid.uuid4())
        self.upload(unknown)
        self.close()
        self.finalizer.finalize(self.cycle,1)
        owner=self.store.get_round(self.cycle)
        self.assertEqual(owner['lifecycle'],'archived')
        document=MRArchiveStore(self.paths.analysis_dir).load(owner)
        self.assertEqual(document['input_outcome']['unprocessed_inputs'][0]['outcome'],'unprocessed_round_ended')
        self.assertIsNone(document['view']['report'])
        with self.assertRaises(CoverageStoreError) as caught:
            self.upload(unknown)
        self.assertEqual(caught.exception.code,'cycle_round_ended')
        self.setUp()
        manifest,_,_=self.register()
        self.upload(manifest['build_id'])
        self.close()
        self.finalizer.finalize(self.cycle,1)
        self.assertEqual(self.store.get_round(self.cycle)['blocked_reason'],'analysis_not_drained')
        self.states.claim(self.cycle)
        self.states.complete_failure(self.cycle,1,'single_build','real_error','fixture failure')
        self.finalizer.finalize(self.cycle,1)
        owner=self.store.get_round(self.cycle)
        self.assertEqual(owner['lifecycle'],'archived')
        document=MRArchiveStore(self.paths.analysis_dir).load(owner)
        self.assertEqual(document['input_outcome']['analysis_error'],'real_error')
        self.assertFalse(document['had_successful_report'])
        self.assertEqual(self.states.get_state(self.cycle)['status'],'failed')

    def test_reopen_requires_fresh_confirmation_and_build_and_keeps_old_cutoff(self):
        manifest,_,_=self.register()
        self.upload(manifest['build_id'])
        self.close()
        old=self.store.get_round(self.cycle)
        self.client.merge_request=replace(self.client.merge_request,state='opened')
        reopened=self.store.observe_mr_lifecycle(self.cycle,self.finalizer.observation(self.client.merge_request,self.client.fetch_latest_version('unused')))
        self.assertEqual(reopened['round_number'],2)
        self.assertIsNone(self.states.get_state(self.cycle)['latest_success_generation'])
        for build in (manifest['build_id'],str(uuid.uuid4())):
            with self.assertRaises(CoverageStoreError) as caught:
                self.upload(build)
            self.assertEqual(caught.exception.code,'round_build_required')
        with self.assertRaises(CoverageStoreError) as caught:
            self.register()
        self.assertEqual(caught.exception.code,'round_confirmation_required')
        fresh,_,_=self.register(confirmation=reopened['confirmation'])
        self.upload(fresh['build_id'])
        config=AnalysisConfiguration(database_path=self.paths.database,data_dir=self.paths.data_dir,analysis_root=self.paths.analysis_dir/'single-build',project_registry=self.registry)
        orchestrator=CycleAnalysisOrchestrator(config)
        before=orchestrator._load_snapshot(self.cycle,1)
        after=orchestrator._load_snapshot(self.cycle,2)
        self.assertEqual([b['id'] for b in before['builds']],[manifest['build_id']])
        self.assertEqual([b['id'] for b in after['builds']],[fresh['build_id']])
        self.assertEqual(self.store.get_round(self.cycle,1)['cutoff_json'],old['cutoff_json'])
        self.assertEqual(self.store.get_current_build_readiness(self.cycle),None)
        self.assertNotEqual(self.states._task_key(self.cycle),old['task_id'])

    def test_archive_failure_and_remote_change_keep_last_valid_state(self):
        self.close()
        with patch.object(MRArchiveStore,'load',side_effect=CoverageReportError('injected_readback','fixture')):
            self.finalizer.finalize(self.cycle,1)
        self.assertIsNone(self.store.get_round(self.cycle)['archive_id'])
        self.assertEqual(self.store.get_round(self.cycle)['lifecycle'],'finalizing')
        self.finalizer.finalize(self.cycle,1)
        self.assertEqual(self.store.get_round(self.cycle)['lifecycle'],'archived')

    def test_corrupt_archive_rejects_without_old_report_fallback(self):
        owner=self.archive()
        path=MRArchiveStore(self.paths.analysis_dir).directory(owner)/'sources'
        next(path.iterdir()).write_bytes(b'changed')
        with self.assertRaises(CoverageReportError) as caught:
            self.new_resolver().resolve_cycle_presentation(self.cycle)
        self.assertEqual(caught.exception.code,'mr_archive_invalid')

    def independent(self,manifest):
        """Publish real completion-bound independent evidence through the existing owner."""
        digest='c'*64
        directory=self.paths.analysis_dir/'single-build'/manifest['build_id']/digest
        directory.mkdir(parents=True)
        build=self.store.get_build(manifest['build_id'])
        with self.store._database() as db:
            runs=[dict(row) for row in db.execute('SELECT * FROM runs WHERE build_id=?',(manifest['build_id'],))]
        inputs=dict(schema_version=1,cycle_id=self.cycle,build_id=manifest['build_id'],input_set_sha256=digest,
            build={key:build[key] for key in ('git_sha','merge_base_sha','target_sha_at_build','coverage_binary','manifest_sha256')},
            runs=[dict(run_id=r['id'],**{key:r[key] for key in ('payload_size','payload_sha256','metadata_sha256')}) for r in runs])
        values={'inputs.json':inputs,'llvm-cov-export.json':self.git.evidence[0]['payload'],
            'summary.json':dict(schema_version=1,status='complete',cycle_id=self.cycle,build_id=manifest['build_id'],input_set_sha256=digest,completed_at='2026-12-01T00:00:00Z')}
        for name,value in values.items():
            (directory/name).write_text(json.dumps(value,sort_keys=True))
        (directory/'merged.profdata').write_bytes(b'fixture')
        outputs={p.name:dict(size=p.stat().st_size,sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in directory.iterdir()}
        (directory/'completion.json').write_text(json.dumps(dict(schema_version=1,status='complete',input_set_sha256=digest,outputs=outputs)))
        BuildEvidenceStore(self.paths.analysis_dir).publish(self.cycle,manifest['build_id'],directory,database_path=self.paths.database)

    def test_independent_evidence_changes_final_mr_without_new_formal_success(self):
        manifest,_,_=self.register()
        self.upload(manifest['build_id'])
        self.formal(manifest['build_id'])
        before=self.resolver.resolve_cycle_presentation(self.cycle)
        self.independent(manifest)
        updated=self.resolver.resolve_cycle_presentation(self.cycle)
        self.assertGreater(updated['projection']['summary']['covered'],before['projection']['summary']['covered'])
        owner=self.archive()
        after=MRArchiveStore(self.paths.analysis_dir).load(owner)
        self.assertEqual(after['snapshot']['summary'],updated['projection']['summary'])
        self.assertEqual(after['analysis_origin']['generation'],1)
        row=after['snapshot']['details'][updated['projection']['files'][0]['file_id']]['lines'][0]
        self.assertIn(manifest['build_id'],json.dumps(row))

    def test_extension_archive_uses_existing_schema2_and_fails_closed_offline(self):
        manifest,_,_=self.register()
        self.upload(manifest['build_id'])
        self.formal(manifest['build_id'])
        self.archive()
        response=self.new_resolver().resolve_presentation(self.client.merge_request.web_url,self.version)
        self.assertTrue(response['can_annotate'])
        self.assertEqual(set(response),set(('schema_version','status','can_annotate','should_poll','mr','cycle','analysis','report','page_version','presentation_id','projection')))
        contracts=Path(__file__).resolve().parents[3]/'chrome_plugins/GitLabCoverageExtension/src/shared/contracts.js'
        child=subprocess.run(['node','-e','const fs=require("fs"),c=require(process.argv[1]);c.validatePresentationResolver(JSON.parse(fs.readFileSync(0,"utf8")));',str(contracts)],input=json.dumps(response),text=True,capture_output=True)
        self.assertEqual(child.returncode,0,child.stderr)
        self.version='121'
        with self.assertRaises(CoverageReportError):
            self.new_resolver().resolve_presentation(self.client.merge_request.web_url,self.version)
        self.client.error=RuntimeError('network unavailable')
        with self.assertRaises(RuntimeError):
            self.new_resolver().resolve_presentation(self.client.merge_request.web_url,'120')
        self.assertEqual(self.new_resolver().resolve_cycle_presentation(self.cycle)['lifecycle'],'archived')

    def test_cutoff_rechecks_upload_commit_after_another_store_observes_close(self):
        other=CoverageStore(self.paths.database,self.paths.data_dir,self.registry,FakeArtifactValidator())
        manifest,_,_=self.register()
        original=self.store._write_verified_stream
        def after_stream(*args,**kwargs):
            result=original(*args,**kwargs)
            self.client.merge_request=replace(self.client.merge_request,state='closed')
            other.observe_mr_lifecycle(self.cycle,self.finalizer.observation(self.client.merge_request,self.client.fetch_latest_version('unused')))
            return result
        metadata=run_metadata(self.cycle,manifest['build_id'])
        with patch.object(self.store,'_write_verified_stream',side_effect=after_stream):
            with self.assertRaises(CoverageStoreError) as caught:
                self.upload(manifest['build_id'],metadata)
        self.assertEqual(caught.exception.code,'cycle_round_ended')
        self.assertFalse((self.paths.data_dir/'cycles'/self.cycle/'runs'/metadata['run_id']).exists())
        self.assertEqual(json.loads(self.store.get_round(self.cycle)['cutoff_json'])['runs'],[])

    def test_archived_round_replays_exact_run_after_payload_deletion_and_rejects_conflict(self):
        manifest,_,_=self.register()
        metadata=run_metadata(self.cycle,manifest['build_id'])
        self.upload(manifest['build_id'],metadata)
        self.formal(manifest['build_id'])
        self.archive()
        self.lock.release()
        cleaner=MRRoundRetirement(self.paths)
        plan=cleaner.run(self.cycle,1)
        cleaner.run(self.cycle,1,apply=True,expected_plan=plan)
        self.assertTrue(self.upload(manifest['build_id'],metadata)[1])
        before=self.states.get_state(self.cycle)
        with self.assertRaises(CoverageStoreError) as caught:
            self.store.save_run(metadata,hashlib.sha256(b'other').hexdigest(),metadata['run_id']+'.profraw',io.BytesIO(b'other'),1024)
        self.assertEqual(caught.exception.code,'run_id_conflict')
        self.assertEqual(self.states.get_state(self.cycle),before)
        self.assertTrue(cleaner.run(self.cycle,1,apply=True,expected_plan=plan)['journal_completed'])

    def test_retirement_resumes_after_each_durable_quarantine_stage(self):
        from ioscoverage.lifecycle.secure_delete import SecureRuntimeDeletion
        for stage in ('isolating','isolated','validated','deleted'):
            with self.subTest(stage=stage):
                if stage!='isolating':
                    self.setUp()
                manifest,_,_=self.register()
                self.upload(manifest['build_id'])
                self.formal(manifest['build_id'])
                self.archive()
                self.lock.release()
                cleaner=MRRoundRetirement(self.paths)
                plan=cleaner.run(self.cycle,1)
                original=SecureRuntimeDeletion._observe_operation
                injected=[]
                def interrupt(secure,actual):
                    original(secure,actual)
                    if actual==stage and not injected:
                        injected.append(actual)
                        raise OSError('controlled process interruption')
                with patch.object(SecureRuntimeDeletion,'_observe_operation',interrupt):
                    with self.assertRaises(RuntimeCleanupError):
                        cleaner.run(self.cycle,1,apply=True,expected_plan=plan)
                self.assertTrue(cleaner.run(self.cycle,1,apply=True,expected_plan=plan)['journal_completed'])
                self.assertEqual(self.new_resolver().resolve_cycle_presentation(self.cycle)['lifecycle'],'archived')

    def test_lifecycle_change_after_durable_publish_does_not_commit_archive_reference(self):
        self.close()
        publish=MRArchiveStore.publish
        def drift(archives,owner,document,sources):
            result=publish(archives,owner,document,sources)
            with self.store._database() as db:
                db.execute('UPDATE cycle_rounds SET revision=revision+1 WHERE task_id=?',(owner['task_id'],))
            return result
        with patch.object(MRArchiveStore,'publish',drift):
            self.finalizer.finalize(self.cycle,1)
        owner=self.store.get_round(self.cycle)
        self.assertIsNone(owner['archive_id'])
        self.assertEqual(owner['blocked_reason'],'lifecycle_changed')
        self.assertTrue(list((self.paths.analysis_dir/'mr-archive'/self.cycle/'1').glob('*/complete.json')))
        self.finalizer.finalize(self.cycle,1)
        self.assertEqual(self.store.get_round(self.cycle)['lifecycle'],'archived')

    def test_mcp_archive_summary_and_paged_lines_remain_readable_after_reopen(self):
        from ioscoverage.server.mcp.service import CoverageMcpService
        manifest,_,_=self.register()
        self.upload(manifest['build_id'])
        self.formal(manifest['build_id'])
        self.independent(manifest)
        owner=self.archive()
        old_id=owner['archive_id']
        self.client.merge_request=replace(self.client.merge_request,state='opened')
        self.store.observe_mr_lifecycle(self.cycle,self.finalizer.observation(self.client.merge_request,self.client.fetch_latest_version('unused')))
        current=self.new_resolver().resolve_cycle_presentation(self.cycle)
        self.assertIsNone(current['report'])
        self.assertEqual(current['projection']['summary']['covered'],0)
        self.client.error=RuntimeError('offline')
        config=SimpleNamespace(coverage_store=self.store,merge_request_coverage_resolver=self.new_resolver(),
            analysis_state_store=self.states,report_store=self.reports,token='fixture-private-cursor',gitlab_mr_client=self.client)
        principal=SimpleNamespace(role='admin',user_id='fixture',scopes={'mcp_read'})
        service=CoverageMcpService(config,principal)
        summary=service.call('get_coverage_summary',dict(cycle_id=self.cycle,round_number=1))
        self.assertEqual(summary['error']['code'],'',summary)
        self.assertIsNone(summary['data']['formal_report'])
        self.assertEqual(summary['data']['analysis']['display_status'],'archived')
        self.assertEqual(summary['data']['presentation_id'],old_id)
        files=service.call('list_coverage_files',dict(cycle_id=self.cycle,presentation_id=old_id))
        self.assertEqual(files['error']['code'],'',files)
        file=files['data']['files'][0]
        detail=service.call('get_file_coverage',dict(cycle_id=self.cycle,presentation_id=old_id,page_version=self.version,file_id=file['file_id'],limit=2))
        self.assertEqual(detail['error']['code'],'',detail)
        self.assertEqual(len(detail['data']['lines']),2)
        self.assertIsNotNone(detail['data']['next_cursor'])

    def test_ordinary_cleanup_retains_archived_round_generations_until_explicit_apply(self):
        from ioscoverage.lifecycle.cleanup import RuntimeDataCleaner
        manifest,_,_=self.register()
        self.upload(manifest['build_id'])
        self.formal(manifest['build_id'])
        owner=self.archive()
        self.client.merge_request=replace(self.client.merge_request,state='opened')
        self.store.observe_mr_lifecycle(self.cycle,self.finalizer.observation(self.client.merge_request,self.client.fetch_latest_version('unused')))
        snapshot=RuntimeDataCleaner(self.paths)._snapshot()
        self.assertTrue(all(state['cycle_id']==self.cycle for state in snapshot['states']))
        self.assertEqual(snapshot['states'][0]['round_lifecycle'],'archived')
        self.assertEqual(snapshot['states'][0]['task_id'],owner['task_id'])
        self.assertEqual(RuntimeDataCleaner(self.paths).run()['planned_release_bytes'],0)

    def test_partial_tree_deletion_recovers_only_journaled_remaining_subset(self):
        from ioscoverage.lifecycle.secure_delete import SecureRuntimeDeletion
        manifest,_,_=self.register()
        self.upload(manifest['build_id'])
        self.formal(manifest['build_id'])
        self.archive()
        self.lock.release()
        cleaner=MRRoundRetirement(self.paths)
        plan=cleaner.run(self.cycle,1)
        original=SecureRuntimeDeletion._delete_directory
        interrupted=[]
        def partial(secure,parent,name):
            if not interrupted:
                interrupted.append(True)
                directory=self.paths.root/secure._operation_quarantine
                file=next(path for path in directory.rglob('*') if path.is_file())
                file.unlink()
                raise OSError('controlled partial deletion')
            return original(secure,parent,name)
        with patch.object(SecureRuntimeDeletion,'_delete_directory',partial):
            with self.assertRaises(RuntimeCleanupError):
                cleaner.run(self.cycle,1,apply=True,expected_plan=plan)
        self.assertTrue(cleaner.run(self.cycle,1,apply=True,expected_plan=plan)['journal_completed'])

    def test_source_branch_deletion_uses_fixed_sha_sync_and_blocks_on_missing_objects(self):
        self.close()
        calls=[]
        def missing(mr,**options):
            calls.append(options)
            raise CoverageReportError('repository_sync_object_missing','unavailable fixed commit')
        self.sync.synchronize=missing
        self.finalizer.finalize(self.cycle,1)
        self.assertTrue(calls[0]['fixed_only'])
        self.assertEqual(self.store.get_round(self.cycle)['blocked_reason'],'repository_sync_object_missing')
        self.assertIsNone(self.store.get_round(self.cycle)['archive_id'])

    def test_unresolved_mark_recovery_is_preserved_as_terminal_audit(self):
        manifest,_,_=self.register()
        self.upload(manifest['build_id'])
        self.formal(manifest['build_id'])
        self.close()
        with patch.object(MRMarkObserver,'reconcile',return_value='fixed_source_unavailable'):
            self.finalizer.finalize(self.cycle,1)
        owner=self.store.get_round(self.cycle)
        self.assertEqual(owner['lifecycle'],'archived')
        document=MRArchiveStore(self.paths.analysis_dir).load(owner)
        self.assertEqual(document['input_outcome']['annotation_outcome'],'unresolved_round_ended')

    def test_v8_migration_failure_rolls_back_round_schema_and_preserves_receipts(self):
        from tests.round_schema_fixture import remove_round_schema
        self.register()
        with sqlite3.connect(self.paths.database) as db:
            remove_round_schema(db)
            before=db.execute('SELECT manifest_sha256,manifest_json FROM builds').fetchall()
        original=self.store._connection
        def connection():
            db=original()
            def authorizer(action,first,second,*rest):
                if action==sqlite3.SQLITE_PRAGMA and first=='user_version' and second=='9':
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            db.set_authorizer(authorizer)
            return db
        with patch.object(self.store,'_connection',connection):
            with self.assertRaises(sqlite3.DatabaseError):
                self.store._initialize_schema()
        with sqlite3.connect(self.paths.database) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],8)
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='cycle_rounds'").fetchone())
            self.assertEqual(db.execute('SELECT manifest_sha256,manifest_json FROM builds').fetchall(),before)
        CoverageStore(self.paths.database,self.paths.data_dir,self.registry,FakeArtifactValidator())
        with sqlite3.connect(self.paths.database) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0],9)
            self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(),[])

    def test_archive_reader_binds_consumed_view_bytes_after_inventory_verification(self):
        owner=self.archive()
        archives=MRArchiveStore(self.paths.analysis_dir)
        path=archives.directory(owner)/'view.json'
        original=archives._inventory
        def replace_after_inventory(*args,**kwargs):
            result=original(*args,**kwargs)
            document=json.loads(path.read_bytes())
            document['archived_at']='2099-01-01T00:00:00Z'
            path.write_text(json.dumps(document))
            return result
        with patch.object(archives,'_inventory',replace_after_inventory):
            with self.assertRaises(CoverageReportError):
                archives.load(owner)

    def test_repository_worker_cuts_off_before_version_failure_then_recovers(self):
        import logging
        from ioscoverage.server.repository_sync import RepositorySyncService
        self.client.merge_request=replace(self.client.merge_request,state='merged')
        service=RepositorySyncService(self.store,self.client,logging.getLogger('archive-fixture'))
        service.finalizer=self.finalizer
        original=self.client.fetch_latest_version
        self.client.fetch_latest_version=lambda *args:(_ for _ in ()).throw(RuntimeError('upstream unavailable'))
        with self.assertRaises(RuntimeError):
            service._synchronize_cycle(self.cycle,())
        self.assertEqual(self.store.get_round(self.cycle)['lifecycle'],'finalizing')
        with self.assertRaises(CoverageStoreError):
            self.register()
        self.client.fetch_latest_version=original
        service._synchronize_cycle(self.cycle,())
        self.assertEqual(self.store.get_round(self.cycle)['lifecycle'],'archived')

    def test_recreated_original_name_stops_resume_even_with_identical_bytes(self):
        from ioscoverage.lifecycle.secure_delete import SecureRuntimeDeletion
        manifest,_,_=self.register()
        self.upload(manifest['build_id'])
        self.formal(manifest['build_id'])
        self.archive()
        self.lock.release()
        cleaner=MRRoundRetirement(self.paths)
        plan=cleaner.run(self.cycle,1)
        original=SecureRuntimeDeletion._observe_operation
        saved=[]
        def interrupt(secure,stage):
            original(secure,stage)
            if stage=='validated' and not saved and (self.paths.root/secure._operation_quarantine).is_file():
                source=self.paths.root/secure._operation_path
                isolated=self.paths.root/secure._operation_quarantine
                saved.append((source,isolated.read_bytes()))
                raise OSError('interruption before unlink')
        with patch.object(SecureRuntimeDeletion,'_observe_operation',interrupt):
            with self.assertRaises(RuntimeCleanupError):
                cleaner.run(self.cycle,1,apply=True,expected_plan=plan)
        saved[0][0].write_bytes(saved[0][1])
        with self.assertRaises(RuntimeCleanupError):
            cleaner.run(self.cycle,1,apply=True,expected_plan=plan)
        self.assertEqual(saved[0][0].read_bytes(),saved[0][1])

    def test_http_archive_cold_read_and_retired_formal_status(self):
        import http.client
        from ioscoverage.server.bootstrap import create_server
        manifest,_,_=self.register()
        self.upload(manifest['build_id'])
        self.formal(manifest['build_id'])
        self.archive()
        self.client.error=RuntimeError('GitLab disconnected')
        server=create_server('127.0.0.1',0,'test-operator',self.paths,self.registry,
            gitlab_mr_client=self.client,anonymous_read=True,start_analysis_scheduler=False,enable_repository_sync=False)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            def request(path):
                connection=http.client.HTTPConnection(*server.server_address,timeout=10)
                try:
                    connection.request('GET',path)
                    response=connection.getresponse()
                    return response.status,json.loads(response.read())
                finally:
                    connection.close()
            base='/api/v1/cycles/'+self.cycle
            status,view=request(base+'/mr-presentation')
            self.assertEqual(status,200,view)
            self.assertFalse(view['can_manage_mr_line_marks'])
            self.assertEqual(view['lifecycle'],'archived')
            status,retired=request(base+'/report')
            self.assertEqual(status,410,retired)
            self.assertEqual(retired['error'],'report_retired')
            self.assertIn('round_number=1',retired['archive_url'])
            file=view['projection']['files'][0]
            from urllib.parse import urlencode
            status,detail=request(base+'/mr-presentation?'+urlencode(dict(page_version=view['page_version'],presentation_id=view['presentation_id'],file_id=file['file_id'])))
            self.assertEqual(status,200,detail)
            self.assertEqual(len(detail['lines']),13)
        finally:
            server.shutdown();server.server_close();thread.join(5)

    def test_no_report_archive_cannot_bypass_extension_detail_gate(self):
        owner=self.archive()
        view=self.new_resolver().resolve_cycle_presentation(self.cycle)
        with self.assertRaises(CoverageReportError) as caught:
            self.new_resolver().resolve_presentation(self.client.merge_request.web_url,self.version,owner['archive_id'],view['projection']['files'][0]['file_id'])
        self.assertEqual(caught.exception.code,'report_not_available')

    def test_pending_build_repair_after_reopen_queues_only_the_original_round(self):
        build_id=str(uuid.uuid4())
        self.upload(build_id)
        old=self.close()
        self.client.merge_request=replace(self.client.merge_request,state='opened')
        self.store.observe_mr_lifecycle(self.cycle,self.finalizer.observation(self.client.merge_request,self.client.fetch_latest_version('unused')))
        manifest,files=build_fixture(self.cycle,build_id)
        manifest.update(git_sha=self.git.a,target_sha_at_build=self.git.base,merge_base_sha=self.git.base)
        fingerprint=hashlib.sha256(self.store._canonical_json_bytes(manifest)).hexdigest()
        self.store.authorize_pending_build(self.cycle,1,build_id,fingerprint,'operator')
        self.register(build_id)
        self.assertEqual(self.states.get_state(self.cycle)['requested_generation'],0)
        prior=self.states.for_task(old['task_id']).get_state(self.cycle)
        self.assertEqual(prior['requested_generation'],1)
        self.assertEqual(prior['status'],'queued')
        self.scheduler.notify_persisted(self.cycle)
        self.assertEqual(list(self.scheduler._queue),[old['task_id']])


    def test_final_readiness_drains_through_real_scheduler_and_orchestrator_before_retirement(self):
        import time
        manifest,_,_=self.register()
        self.upload(manifest['build_id'])
        self.formal(manifest['build_id'])
        target=self.git.commit({'File.swift':self.git.original+'new_untested_call()\n'})
        self.client.merge_request=replace(self.client.merge_request,head_sha=target)
        self.version='121'
        configuration=AnalysisConfiguration(database_path=self.paths.database,data_dir=self.paths.data_dir,
            analysis_root=self.paths.analysis_dir/'single-build',project_registry=self.registry)
        def single(cycle_id,build_id,run_ids):
            self.independent(manifest)
            directory=self.paths.analysis_dir/'single-build'/build_id/('c'*64)
            return SimpleNamespace(input_set_sha256='c'*64,output_directory=directory)
        orchestrator=CycleAnalysisOrchestrator(configuration,single_build_analyzer=SimpleNamespace(analyze=single))
        self.scheduler.orchestrator_factory=lambda:orchestrator
        self.scheduler.start()
        self.addCleanup(lambda:self.scheduler.shutdown(timeout=5))
        self.close()
        self.finalizer.finalize(self.cycle,1)
        deadline=time.monotonic()+5
        while time.monotonic()<deadline:
            state=self.states.get_state(self.cycle)
            if state['completed_generation']==2:
                break
            time.sleep(.01)
        self.assertEqual(state['error_stage'],'input_readiness',state)
        self.assertEqual(state['latest_success_generation'],1)
        self.finalizer.finalize(self.cycle,1)
        self.assertEqual(self.store.get_round(self.cycle)['lifecycle'],'archived')
        self.assertTrue(self.scheduler.shutdown(timeout=5))
        self.lock.release()
        cleaner=MRRoundRetirement(self.paths)
        plan=cleaner.run(self.cycle,1)
        self.assertFalse(plan['blocked'],plan)
        self.assertTrue(cleaner.run(self.cycle,1,apply=True,expected_plan=plan)['journal_completed'])

    def test_archived_mark_observation_and_recovery_stop_even_when_writer_disabled(self):
        self.archive()
        before=self.marks.snapshot(self.cycle)
        self.assertFalse(self.marks.observe(self.cycle,'121',self.git.a))
        self.assertFalse(self.marks.advance(self.cycle,before[0]['revision'],[]))
        self.assertFalse(self.marks.tracks_marks(self.cycle))
        self.assertEqual(self.marks.snapshot(self.cycle),before)

    def test_reopened_build_cannot_take_an_old_pending_receipt(self):
        build_id=str(uuid.uuid4())
        receipt,_=self.upload(build_id)
        old=self.close()
        self.client.merge_request=replace(self.client.merge_request,state='opened')
        current=self.store.observe_mr_lifecycle(self.cycle,self.finalizer.observation(self.client.merge_request,self.client.fetch_latest_version('unused')))
        with self.assertRaises(CoverageStoreError) as caught:
            self.register(build_id,current['confirmation'])
        self.assertEqual(caught.exception.code,'build_round_conflict')
        with self.store._database() as db:
            run=dict(db.execute('SELECT * FROM runs WHERE id=?',(receipt['id'],)).fetchone())
            self.assertIsNone(db.execute('SELECT id FROM builds WHERE id=?',(build_id,)).fetchone())
        self.assertEqual((run['round_number'],run['state']),(1,'pending_build'))
        self.finalizer.finalize(self.cycle,old['round_number'])
        self.assertEqual(self.store.get_round(self.cycle,1)['lifecycle'],'archived')

    def test_snapshot_rejects_cross_round_run_build_membership(self):
        from ioscoverage.analysis.orchestrator import CycleAnalysisOrchestrationError
        manifest,_,_=self.register()
        self.upload(manifest['build_id'])
        # Model a previously accepted inconsistent database; never silently omit it.
        with self.store._database() as db:
            db.execute('DROP TRIGGER runs_round_immutable')
            db.execute('UPDATE runs SET round_number=2 WHERE build_id=?',(manifest['build_id'],))
        config=AnalysisConfiguration(database_path=self.paths.database,data_dir=self.paths.data_dir,analysis_root=self.paths.analysis_dir/'single-build',project_registry=self.registry)
        with self.assertRaises(CycleAnalysisOrchestrationError) as caught:
            CycleAnalysisOrchestrator(config)._load_snapshot(self.cycle,1)
        self.assertEqual(caught.exception.code,'run_build_round_mismatch')

    def test_retirement_resume_rechecks_legacy_and_managed_failed_consumers(self):
        from datetime import datetime,timezone
        from ioscoverage.lifecycle.secure_delete import SecureRuntimeDeletion
        for managed in (False,True):
            with self.subTest(managed=managed):
                if managed:
                    self.setUp()
                manifest,_,_=self.register()
                self.upload(manifest['build_id'])
                self.formal(manifest['build_id'])
                self.independent(manifest)
                self.archive()
                self.lock.release()
                cleaner=MRRoundRetirement(self.paths)
                plan=cleaner.run(self.cycle,1)
                original=SecureRuntimeDeletion._observe_operation
                def interrupt(secure,stage):
                    original(secure,stage)
                    if stage=='isolating':
                        raise OSError('stop before first isolation')
                with patch.object(SecureRuntimeDeletion,'_observe_operation',interrupt):
                    with self.assertRaises(RuntimeCleanupError):
                        cleaner.run(self.cycle,1,apply=True,expected_plan=plan)
                if managed:
                    attempt=uuid.uuid4().hex
                    directory=self.paths.analysis_dir/'.failed'/('android-attempt-'+self.cycle+'-'+attempt)
                    attachment=directory/'attachments'/'android-build'
                    attachment.mkdir(parents=True)
                    (directory/'failure.json').write_text(json.dumps(dict(schema_version=1,status='failed',cycle_id=self.cycle,attempt_id=attempt,failed_at=datetime.now(timezone.utc).isoformat())))
                else:
                    attachment=self.paths.analysis_dir/'.failed'/'legacy-recovery'
                    attachment.mkdir(parents=True)
                (attachment/'inputs.json').write_text(json.dumps(dict(cycle_id=self.cycle,build_id=manifest['build_id'])))
                self.assertIn('failed_recovery_dependency',cleaner.run(self.cycle,1)['blocked'])
                with self.assertRaises(RuntimeCleanupError):
                    cleaner.run(self.cycle,1,apply=True,expected_plan=plan)
                for candidate in plan['candidates']:
                    self.assertTrue((self.paths.root/candidate['path']).exists(),candidate['path'])

    def test_extension_rejects_old_archive_and_live_details_after_same_refs_reopen(self):
        manifest,_,_=self.register()
        self.upload(manifest['build_id'])
        self.formal(manifest['build_id'])
        resolver=self.new_resolver()
        url=self.client.merge_request.web_url
        live=resolver.resolve_presentation(url,self.version)
        self.archive()
        archived=resolver.resolve_presentation(url,self.version)
        self.client.merge_request=replace(self.client.merge_request,state='opened')
        self.store.observe_mr_lifecycle(self.cycle,self.finalizer.observation(self.client.merge_request,self.client.fetch_latest_version('unused')))
        self.assertFalse(resolver.resolve_presentation(url,self.version)['can_annotate'])
        for view in (live,archived):
            with self.subTest(presentation=view['presentation_id']):
                file_id=view['projection']['files'][0]['file_id']
                with self.assertRaises(CoverageReportError) as caught:
                    resolver.resolve_presentation(url,self.version,view['presentation_id'],file_id)
                self.assertEqual(caught.exception.code,'presentation_expired')
        historical=resolver.resolve_cycle_presentation(self.cycle,round_number=1)
        detail=resolver.resolve_cycle_presentation(self.cycle,self.version,archived['presentation_id'],historical['projection']['files'][0]['file_id'])
        self.assertTrue(detail['lines'])

    def test_extension_rejects_reopening_and_new_version_before_the_background_round_observation(self):
        manifest,_,_=self.register()
        self.upload(manifest['build_id'])
        self.formal(manifest['build_id'])
        resolver=self.new_resolver()
        url=self.client.merge_request.web_url
        live=resolver.resolve_presentation(url,self.version)
        self.archive()
        archived=resolver.resolve_presentation(url,self.version)
        file_id=archived['projection']['files'][0]['file_id']
        with self.assertRaises(CoverageReportError) as expired:
            resolver.resolve_presentation(url,self.version,live['presentation_id'],file_id)
        self.assertEqual(expired.exception.code,'presentation_expired')
        for change in ('reopened','new_version'):
            with self.subTest(change=change):
                self.client.merge_request=replace(self.client.merge_request,state='opened' if change=='reopened' else 'closed')
                self.version='120' if change=='reopened' else '121'
                # GitLab can still serve the old selected page at identical refs.
                self.client.fetch_version_refs=lambda *args:self.diff()
                for detail in (False,True):
                    with self.assertRaises(CoverageReportError) as expired:
                        resolver.resolve_presentation(url,'120',*([archived['presentation_id'],file_id] if detail else []))
                    self.assertEqual(expired.exception.code,'presentation_expired')
                self.assertEqual(self.store.get_round(self.cycle)['round_number'],1)
                self.assertEqual(self.store.get_round(self.cycle)['lifecycle'],'archived')

    def test_closed_sync_services_required_shas_before_pending_finalization(self):
        import logging
        from ioscoverage.server.repository_sync import RepositorySyncService
        build_id=str(uuid.uuid4())
        self.upload(build_id)
        self.close()
        service=RepositorySyncService(self.store,self.client,logging.getLogger('archive-fixture'))
        service.finalizer=self.finalizer
        required=(self.git.a,self.git.base)
        with patch.object(service._synchronizer,'synchronize') as sync:
            service._synchronize_cycle(self.cycle,required)
        sync.assert_called_once_with(self.client.merge_request,required_shas=required,fixed_only=True)
        self.assertEqual(self.store.get_round(self.cycle)['lifecycle'],'archived')

    def test_archive_cold_reads_share_slots_single_flight_and_paged_snapshot(self):
        from concurrent.futures import ThreadPoolExecutor
        self.archive()
        resolver=self.new_resolver()
        slots=resolver._projection_slots
        started=threading.Barrier(4)
        entered=threading.Event()
        original=MRArchiveStore.load
        def load(archives,owner):
            entered.set()
            return original(archives,owner)
        def read():
            started.wait(timeout=3)
            return resolver.resolve_cycle_presentation(self.cycle)
        slots.acquire()
        slots.acquire()
        with ThreadPoolExecutor(max_workers=3) as pool,patch.object(MRArchiveStore,'load',autospec=True,side_effect=load) as loaded:
            futures=[pool.submit(read) for _ in range(3)]
            started.wait(timeout=3)
            try:
                bypassed=entered.wait(.2)
            finally:
                slots.release()
                slots.release()
            views=[future.result(timeout=5) for future in futures]
            self.assertFalse(bypassed,'archive validation bypassed both occupied cold slots')
            self.assertEqual(loaded.call_count,1)
            view=views[0]
            snapshot=resolver._cycle_presentation_snapshot(self.cycle,view['page_version'],view['presentation_id'])
            self.assertIs(snapshot,resolver._cycle_presentation_snapshot(self.cycle,view['page_version'],view['presentation_id']))
            file_id=view['projection']['files'][0]['file_id']
            for offset in (0,1):
                page=resolver.cycle_presentation_file_page(self.cycle,view['page_version'],view['presentation_id'],file_id,offset,1,lambda row:True,lambda row:dict(row))
                self.assertEqual(len(page['lines']),1)
            detail=resolver.resolve_cycle_presentation(self.cycle,view['page_version'],view['presentation_id'],file_id)
            original_source=snapshot['details'][file_id]['lines'][0]['source_text']
            detail['lines'][0]['source_text']='request-local mutation'
            self.assertEqual(snapshot['details'][file_id]['lines'][0]['source_text'],original_source)
            view['projection']['files'][0]['repo_relative_path']='request-local mutation'
            self.assertNotEqual(snapshot['files'][0]['repo_relative_path'],'request-local mutation')
            self.assertEqual(loaded.call_count,1)

    def test_repository_shutdown_cancels_both_finalization_waits(self):
        import logging
        from ioscoverage.server.repository_sync import RepositorySyncService
        for boundary in ('scheduler','mutation'):
            with self.subTest(boundary=boundary):
                if boundary=='mutation':
                    self.setUp()
                self.close()
                service=RepositorySyncService(self.store,self.client,logging.getLogger('archive-fixture'))
                service.finalizer=self.finalizer
                entered=threading.Event()
                finished=threading.Event()
                errors=[]
                if boundary=='scheduler':
                    self.scheduler._running_cycle=self.cycle
                    target=self.scheduler
                    method='pause_and_wait_idle'
                else:
                    self.store._mutation_lock.acquire()
                    target=self.store
                    method='maintenance_guard'
                original=getattr(target,method)
                def wait(*args,**kwargs):
                    entered.set()
                    return original(*args,**kwargs)
                def shutdown():
                    try:
                        service.shutdown()
                    except Exception as error:
                        errors.append(error)
                    finally:
                        finished.set()
                with patch.object(target,method,side_effect=wait):
                    service._worker=(threading.Thread(target=service._synchronize_cycle,args=(self.cycle,()))
                        if boundary=='scheduler' else threading.Thread(target=self.finalizer.finalize,
                            args=(self.cycle,1),kwargs={'cancellation_event':service._cancellation}))
                    service._worker.start()
                    self.assertTrue(entered.wait(3))
                    stopper=threading.Thread(target=shutdown)
                    stopper.start()
                    stopped=finished.wait(1)
                    # Always release fixtures, even when reproducing an uncancellable wait.
                    if boundary=='scheduler':
                        with self.scheduler._condition:
                            self.scheduler._running_cycle=None
                            self.scheduler._condition.notify_all()
                    else:
                        self.store._mutation_lock.release()
                    stopper.join(3)
                    service._worker.join(3)
                self.assertTrue(stopped,'repository shutdown waited for analysis/guard release')
                self.assertFalse(errors)
                self.assertFalse(self.scheduler._paused)
                self.assertIsNone(self.store.get_round(self.cycle)['archive_id'])
