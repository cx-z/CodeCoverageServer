"""Offline conversion is resumable, input-preserving and isolated from startup readers."""

import json
import io
import copy
import shutil
import uuid
import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch

from ioscoverage.runtime import RuntimePaths
from ioscoverage.server.deployment import ServerDeploymentConfiguration
from ioscoverage.storage.android_measurability import validate_active_contexts
from ioscoverage.lifecycle.runtime_lock import RuntimeProcessLock,RuntimeLockError
from ioscoverage.operations.android_measurability_migration import Migration
from tests.storage import test_android_p1 as p1


class AndroidMeasurabilityMigrationTests(unittest.TestCase):
    def setUp(self):
        f=p1.AndroidP1Tests();f.setUp();self.addCleanup(f.doCleanups);self.f=f
        manifest=f.manifest()
        artifacts=f.artifacts(manifest,legacy=True)
        self.legacy_manifest=copy.deepcopy(manifest)
        self.legacy_artifacts={role:(name,stream.getvalue()) for role,(name,stream) in artifacts.items()}
        # Represent an already accepted old installation, rather than weaken
        # today's new-Build receipt gate in production.
        with patch('ioscoverage.storage.android_measurability.receipt_context'), \
                patch('ioscoverage.storage.android_measurability.register_context'):
            f.store.register_build(manifest,artifacts,1024*1024)
        self.paths=RuntimePaths.from_root(f.root);self.paths.prepare_directories()
        self.paths.projects_file.write_text(json.dumps(f.registry.to_document()))
        with closing(sqlite3.connect(f.store.database_path)) as source,closing(sqlite3.connect(self.paths.database)) as target:
            source.backup(target)
        self.deployment=ServerDeploymentConfiguration(self.paths,schema_version=2,enabled_platforms=frozenset({'android'}))
        self.operation=Migration(self.deployment,f.root/'operation')
        self.engine=dict(jacoco_version='0.8.16',policy='fixture',jars={})
        self.addCleanup(patch.stopall)
        patch('ioscoverage.operations.android_measurability_migration.toolchain.load',return_value=(None,None,self.engine)).start()

    def test_plan_apply_verify_reentry_preserves_inputs_and_requires_explicit_unproven(self):
        plan=self.operation.plan()
        self.assertEqual(len(plan['objects']),1)
        self.assertTrue(plan['objects'][0]['unproven'])
        with self.assertRaises(ValueError):validate_active_contexts(self.paths,self.f.registry)
        original={p:p.read_bytes() for p in self.paths.data_dir.rglob('*') if p.is_file()}
        self.operation.apply()
        with self.assertRaisesRegex(ValueError,'verify before startup'):
            validate_active_contexts(self.paths,self.f.registry)
        result=self.operation.verify()
        self.assertEqual(result['unproven'],1)
        validate_active_contexts(self.paths,self.f.registry)
        self.operation.apply();self.operation.verify()
        for path,raw in original.items():self.assertEqual(path.read_bytes(),raw)

    def test_interruption_after_context_publication_is_closed_until_exact_reentry(self):
        self.operation.plan()
        with patch('ioscoverage.operations.android_measurability_migration.bind_build',side_effect=OSError('injected index publication')):
            with self.assertRaises(OSError):self.operation.apply()
        with self.assertRaises(ValueError):validate_active_contexts(self.paths,self.f.registry)
        self.operation.apply();self.operation.verify()
        validate_active_contexts(self.paths,self.f.registry)

    def test_live_lease_refusal_and_corrupted_original_never_make_a_backup_or_reference(self):
        plan=self.operation.plan()
        with RuntimeProcessLock(self.paths.server_lock):
            with self.assertRaises(RuntimeLockError):self.operation.apply()
        artifact=next(self.paths.data_dir.rglob('app.apk'))
        artifact.write_bytes(artifact.read_bytes()+b'damage')
        with self.assertRaisesRegex(ValueError,'original input changed'):self.operation.apply()
        self.assertFalse((self.operation.work/'backup').exists())

    def test_damaged_backup_and_plan_digest_are_not_silently_replaced(self):
        self.operation.plan();self.operation.apply();self.operation.verify()
        backup=self.operation.work/'backup/coverage.sqlite3'
        backup.write_bytes(backup.read_bytes()+b'damage')
        with self.assertRaisesRegex(ValueError,'backup is damaged'):self.operation.apply()

    def test_old_package_run_and_exact_build_replay_after_migration(self):
        self.operation.plan();self.operation.apply();self.operation.verify()
        from ioscoverage.storage.coverage_store import CoverageStore
        self.f.store=CoverageStore(self.paths.database,self.paths.data_dir,self.f.registry,object())
        artifacts={role:(name,io.BytesIO(raw)) for role,(name,raw) in self.legacy_artifacts.items()}
        with patch('ioscoverage.storage.android_measurability.register_context',side_effect=AssertionError('replay must not renormalize')):
            self.assertTrue(self.f.store.register_build(self.legacy_manifest,artifacts,1024*1024)[1])
        metadata=self.f.metadata()
        receipt,replay=self.f.upload(metadata)
        self.assertTrue(receipt['analyzable']);self.assertFalse(replay)
        self.assertTrue(self.f.upload(metadata)[1])
        validate_active_contexts(self.paths,self.f.registry)

    def test_plan_tampering_and_conflicting_published_context_reject(self):
        plan=self.operation.plan()
        path=self.operation.work/'plan.json'
        changed=copy.deepcopy(plan);changed['objects'][0]['unproven']=False
        path.write_text(json.dumps(changed))
        with self.assertRaisesRegex(ValueError,'plan identity differs'):self.operation.apply()
        path.write_text(json.dumps(plan));self.operation.apply();self.operation.verify()
        context=next((self.paths.analysis_dir/'android-measurability').rglob('measurability.json'))
        context.write_bytes(context.read_bytes()+b' ')
        with self.assertRaises(Exception):self.operation.apply()

    def test_readiness_after_independent_pass_preserves_no_formal_success_and_requires_outputs(self):
        from ioscoverage.storage.coverage_store import CoverageStore
        from ioscoverage.analysis.orchestrator import CycleAnalysisOrchestrationError
        self.f.store=CoverageStore(self.paths.database,self.paths.data_dir,self.f.registry,object())
        self.f.upload(self.f.metadata())
        self.operation.plan()
        error=CycleAnalysisOrchestrationError('input_readiness','current_build_has_no_analyzable_runs','Current Build has no Run')
        with patch('ioscoverage.operations.android_measurability_migration.ProcessCycleAnalysisOrchestrator') as factory:
            factory.return_value.has_active_process_group.return_value=False
            factory.return_value.analyze.side_effect=error
            result=self.operation.apply()
            self.assertEqual(next(iter(result['rounds'].values()))['status'],'independent_only')
            self.operation.apply()
            self.assertEqual(factory.return_value.analyze.call_count,1)
        # A readiness label alone cannot stand in for validated independent evidence.
        with self.assertRaises(Exception):self.operation.verify()
        with self.assertRaises(ValueError):validate_active_contexts(self.paths,self.f.registry)

    def test_interrupted_config_or_state_backup_resumes_with_exact_source_inventory(self):
        from ioscoverage.analysis.android.publication import file_identity
        for directory in ('config','state'):
            for name in ('first','second'):(self.paths.root/directory/(name+'.json')).write_text(name)
        original_copy=shutil.copytree
        for directory in ('config','state'):
            with self.subTest(directory=directory):
                operation=Migration(self.deployment,self.f.root/('backup-interruption-'+directory))
                plan=operation.plan()
                def interrupted(source,target,**kwargs):
                    if source.name!=directory:return original_copy(source,target,**kwargs)
                    target.mkdir()
                    first=next(path for path in source.iterdir() if path.is_file() and path.name!='server.lock')
                    shutil.copyfile(first,target/first.name)
                    raise OSError('injected partial directory copy')
                with patch('ioscoverage.operations.android_measurability_migration.shutil.copytree',side_effect=interrupted):
                    with self.assertRaises(OSError):operation._backup(plan)
                self.assertFalse((operation.work/'backup/complete.json').exists())
                operation._backup(plan)
                marker=json.loads((operation.work/'backup/complete.json').read_bytes())
                expected={path.relative_to(self.paths.root).as_posix():file_identity(path)
                          for name in ('config','state') for path in (self.paths.root/name).rglob('*')
                          if path.is_file() and path.name!='server.lock'}
                self.assertEqual(marker['source_outputs'],expected)
                self.assertEqual(set(marker['outputs']),{'coverage.sqlite3',*expected})
                operation._backup(plan)

    def test_plan_retains_frozen_formal_raw_and_history_without_a_current_candidate(self):
        from ioscoverage.storage.analysis_state import AnalysisStateStore
        from ioscoverage.analysis.android.publication import file_identity
        cycle=self.f.cycle['id'];build=self.f.build_id
        raw_sha='1'*64;formal_sha='2'*64;orchestration_sha='3'*64;history_sha='4'*64
        history_build=str(uuid.uuid4())
        history=self.paths.analysis_dir/'android-build'/cycle/history_build/history_sha
        history.mkdir(parents=True);(history/'complete.json').write_text('{}')
        current=dict(build_id=build,input_set_sha256=raw_sha,completion=dict(size=2,sha256='5'*64))
        inputs=dict(formal_format='fixture',current_raw=current,historical_evidence=[dict(
            build_id=history_build,input_sha=history_sha,completion_sha=file_identity(history/'complete.json')['sha256'])])
        formal=self.paths.analysis_dir/'cycle-coverage'/cycle/build/formal_sha
        orchestration=self.paths.analysis_dir/'cycle-latest'/cycle/orchestration_sha
        for directory,document in ((formal,inputs),(orchestration,{})):
            directory.mkdir(parents=True);(directory/'inputs.json').write_text(json.dumps(document))
            (directory/'complete.json').write_text(json.dumps(dict(outputs={'inputs.json':file_identity(directory/'inputs.json')})))
        states=AnalysisStateStore(self.paths.database);states.request_analysis(cycle,'manual_retry');generation=states.claim(cycle)
        states.complete_success(cycle,generation,dict(orchestration_input_sha256=orchestration_sha,
            cycle_input_set_sha256=formal_sha,current_build_id=build,output_directory='cycle-latest/'+cycle+'/'+orchestration_sha,summary={}))
        report=dict(current_build_id=build,cycle_input_set_sha256=formal_sha,orchestration_input_sha256=orchestration_sha)
        def remember(owner,target,sha,completion,originals):
            originals['analysis/protected-formal-'+sha]=dict(size=1,sha256='6'*64)
        with patch.object(self.operation,'_remember_independent',side_effect=remember) as retain, patch(
                'ioscoverage.storage.reports.CoverageReportStore.get_report',return_value=report),patch(
                'ioscoverage.storage.android_formal_contract.validate_history'):
            plan=self.operation.plan()
        self.assertIsNone(plan['objects'][0]['candidate'])
        self.assertEqual(retain.call_count,2)
        self.assertIn('analysis/protected-formal-'+raw_sha,plan['originals'])
        self.assertIn('analysis/protected-formal-'+history_sha,plan['originals'])
