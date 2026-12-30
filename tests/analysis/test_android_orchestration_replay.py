"""A completed rename alone cannot make a failed durability attempt successful."""

import json
import shutil
import sqlite3
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ioscoverage.analysis.android import publication
from ioscoverage.analysis.android.analyzer import AndroidCycleAnalyzer
from ioscoverage.analysis.android import build_sources
from ioscoverage.analysis.command_runner import EvidenceCommandRunner
from ioscoverage.analysis.orchestrator import CycleAnalysisOrchestrationError
from ioscoverage.analysis.scheduler import AnalysisScheduler
from ioscoverage.storage import android_raw
from ioscoverage.storage.analysis_state import AnalysisStateStore
from ioscoverage.storage.android_fixed_contract import FORMAT as FIXED
from ioscoverage.storage.android_independent_contract import FORMAT,INTERMEDIATE_STORAGE,TRIMMED_INTERMEDIATE_STORAGE
from ioscoverage.analysis.android.structure_storage import FORMAT as GRAPH
from ioscoverage.storage.android_formal_contract import DELTA_FORMAT
from ioscoverage.storage.reports import CoverageReportStore
from tests.lifecycle import test_android_independent_cleanup as independent
from tests.lifecycle import test_android_formal_raw_reference as formal


class AndroidOrchestrationReplayTests(unittest.TestCase):
    """Use real formal/raw/fixed completions and both analyzer publication branches."""

    def _prepared_replay(self):
        """Build real candidate and prior formal publications around a fixture engine."""
        f=independent.AndroidIndependentCleanupTests()
        f.independent_format=FORMAT;f.raw_storage=android_raw.OCCURRENCE_FORMAT
        f.fixed_storage=FIXED;f.intermediate_storage=INTERMEDIATE_STORAGE
        f.setUp();self.addCleanup(f.doCleanups)
        publisher=formal.AndroidFormalRawReferenceTests()
        publisher.f=f;publisher.store=CoverageReportStore(f.paths.analysis_dir,None)
        publisher.formal_format=DELTA_FORMAT
        previous,_=publisher.formal(f.old)
        # Only bundle/tool execution is substituted; original inputs,
        # completion resolution, formal proofs, _finish and replay are real.
        build=dict(f.snapshot['builds'][0],git_sha=f.inputs['git_sha'],created_at='1')
        manifest=json.loads(build['manifest_json'])
        build_dir=f.paths.data_dir/'cycles'/f.cycle/'builds'/f.build
        artifact=build_dir/'artifacts'/'bundle.zip';artifact.parent.mkdir();artifact.write_bytes(b'fixture bundle')
        manifest['artifacts']={'analysis_bundle':dict(filename=artifact.name,**publication.file_identity(artifact))}
        (build_dir/'manifest.json').write_bytes(publication.encoded(manifest)+b'\n')
        build.update(manifest_json=json.dumps(manifest),manifest_sha256=publication.identity(manifest))
        from ioscoverage.analysis.android.measurability import create
        from ioscoverage.storage.android_measurability import publish_context,bind_build
        from ioscoverage.analysis.android.inputs import independent_inputs
        context=create(project='fixture',git_sha=manifest['git_sha'],variant=manifest['variant'],manifest_sha256=build['manifest_sha256'])
        scope=publish_context(f.paths.analysis_dir,f.cycle,context)
        bind_build(f.paths.analysis_dir,f.cycle,f.build,(),scope)
        raw_inputs=independent_inputs(engine=f.inputs['engine'],cycle=dict(id=f.cycle,project='fixture'),
            manifest=manifest,manifest_sha256=build['manifest_sha256'],runs=sorted(f.run_inputs,key=lambda r:r['id']),measurability=scope)
        # The producer leaves unmapped lines out of canonical raw evidence.
        raw_evidence = android_raw.load(f.old/'line-evidence.json', raw_inputs)
        raw_evidence['lines'] = [row for row in raw_evidence['lines']
                                 if row['covered'] + row['missed'] > 0]
        raw = f.publish(raw_inputs, {'line-evidence.json': raw_evidence,'measurability.json':context})
        current, _ = publisher.formal(raw, source_projection=build_sources.FORMAT)
        self.assertTrue((current / build_sources.OUTPUT).is_file())
        orchestration=f.paths.analysis_dir/'cycle-latest'/f.cycle/current.name
        shutil.rmtree(orchestration)
        stage=f.paths.analysis_dir/'recovery-stage';stage.mkdir()
        config=SimpleNamespace(analysis_root=f.paths.analysis_dir/'single-build',database_path=f.paths.database,
            data_dir=f.paths.data_dir,project_repository=lambda _:None)
        analyzer=AndroidCycleAnalyzer(config)
        summary=json.loads((current/'summary.json').read_bytes())
        snapshot=dict(cycle=dict(id=f.cycle,head_sha=build['git_sha'],project='fixture'),
            builds=[build],runs=[dict(r,metadata_json=(f.paths.data_dir/'cycles'/f.cycle/'runs'/r['id']/'metadata.json').read_text()) for r in f.snapshot['runs']])
        return SimpleNamespace(paths=f.paths, cycle=f.cycle, build=f.build, publisher=publisher,
            previous=previous, raw=raw, current=current, orchestration=orchestration, stage=stage,
            analyzer=analyzer, summary=summary, snapshot=snapshot, engine=raw_inputs['engine'])

    def test_post_rename_error_replay_resyncs_cycle_and_orchestration_before_success(self):
        """Retry failed syncs, retain genuine old success and reuse immutable result bytes."""
        for failed_parent in ('cycle','orchestration'):
            with self.subTest(failed_parent=failed_parent):
                replay=self._prepared_replay()
                current,orchestration=replay.current,replay.orchestration
                publisher=replay.publisher
                state=publisher.state(replay.previous)
                old_report=publisher.store._load_state(replay.cycle,state)
                old_files={p:publication.file_identity(p) for p in replay.paths.analysis_dir.rglob('*') if p.is_file()}
                real_sync=publication.sync
                def interrupted(path):
                    if path==orchestration.parent:raise OSError('injected post-rename ancestry sync')
                    return real_sync(path)
                with patch.object(publication,'sync',side_effect=interrupted):
                    with self.assertRaisesRegex(OSError,'post-rename'):
                        replay.analyzer._finish(replay.stage,current,orchestration,replay.summary,current.name)
                self.assertTrue((orchestration/'complete.json').is_file())
                frozen={p:publication.file_identity(p) for p in (replay.raw,current,orchestration) for p in p.rglob('*') if p.is_file()}
                boundary=current.parent if failed_parent=='cycle' else orchestration.parent
                def retry_failure(path):
                    if path==boundary:raise OSError('injected replay ancestry sync')
                    return real_sync(path)
                with patch('ioscoverage.analysis.android.analyzer.toolchain.load',return_value=(Path('/fixture/java'),Path('/fixture/helper'),replay.engine)), \
                     patch('ioscoverage.analysis.android.analyzer.validate_bundle'), \
                     patch('ioscoverage.analysis.android.analyzer.read_archive',return_value={}), \
                     patch.object(EvidenceCommandRunner,'run',side_effect=AssertionError('replay launched helper')):
                    with patch.object(publication,'sync',side_effect=retry_failure):
                        with self.assertRaises(CycleAnalysisOrchestrationError) as rejected:
                            replay.analyzer._analyze(replay.snapshot)
                    self.assertIsInstance(rejected.exception.__cause__,OSError)
                    self.assertEqual(publisher.store._load_state(replay.cycle,state),old_report)
                    synced=[]
                    def recorded(path):
                        synced.append(path);return real_sync(path)
                    with patch.object(publication,'sync',side_effect=recorded):
                        result=replay.analyzer._analyze(replay.snapshot)
                    self.assertTrue(result.idempotent_replay)
                    self.assertEqual(result.output_directory,orchestration)
                    for directory in (current,orchestration):
                        self.assertIn(directory/'complete.json',synced)
                        parent=directory
                        while True:
                            self.assertIn(parent,synced)
                            if parent.parent==parent:break
                            parent=parent.parent
                    self.assertLess(synced.index(current),synced.index(orchestration))
                for path,descriptor in {**old_files,**frozen}.items():
                    self.assertEqual(publication.file_identity(path),descriptor)
                self.assertEqual(publisher.store._load_state(replay.cycle,state),old_report)

    def test_invalid_formal_reference_does_not_replace_persisted_success(self):
        """Reject a stale formal reference at replay and preserve the readable SQLite success."""
        replay=self._prepared_replay()
        previous,current,orchestration=replay.previous,replay.current,replay.orchestration
        replay.analyzer._finish(replay.stage,current,orchestration,replay.summary,current.name)
        old_orchestration=replay.paths.analysis_dir/'cycle-latest'/replay.cycle/previous.name
        with sqlite3.connect(replay.paths.database) as database:
            database.execute('CREATE TABLE coverage_cycles (id TEXT PRIMARY KEY)')
            database.execute('INSERT INTO coverage_cycles VALUES (?)',(replay.cycle,))
        state=AnalysisStateStore(replay.paths.database)
        state.request_analysis(replay.cycle,'manual_retry')
        state.complete_success(replay.cycle,state.claim(replay.cycle),dict(
            orchestration_input_sha256=previous.name,cycle_input_set_sha256=previous.name,
            current_build_id=replay.build,output_directory=str(old_orchestration),summary={}))
        reader=CoverageReportStore(replay.paths.analysis_dir,state)
        previous_report=reader.get_report(replay.cycle)

        results_path=orchestration/'results.json'
        completion_path=orchestration/'complete.json'
        summary_path=orchestration/'summary.json'
        valid_results=results_path.read_bytes()
        valid_completion=completion_path.read_bytes()
        valid_summary=summary_path.read_bytes()
        stale_reference=publication.reference(previous,'cycle_input_set_sha256',previous.name)

        scheduler=AnalysisScheduler(state,lambda:SimpleNamespace(analyze=lambda _:replay.analyzer._analyze(replay.snapshot)))
        with patch('ioscoverage.analysis.android.analyzer.toolchain.load',return_value=(Path('/fixture/java'),Path('/fixture/helper'),replay.engine)), \
             patch('ioscoverage.analysis.android.analyzer.validate_bundle'), \
             patch('ioscoverage.analysis.android.analyzer.read_archive',return_value={}), \
             patch.object(EvidenceCommandRunner,'run',side_effect=AssertionError('replay launched helper')):
            scheduler.start()
            try:
                for path,original,section,fields in (
                    (results_path,valid_results,'cycle_coverage_result',stale_reference),
                    (summary_path,valid_summary,None,{'cycle_input_set_sha256':previous.name,'completed_at':''}),
                ):
                    for field,value in fields.items():
                        with self.subTest(output=path.name,field=field):
                            document=json.loads(original)
                            updated=document[section] if section else document
                            updated[field]=value
                            path.write_bytes(publication.encoded(document)+b'\n')
                            completion=json.loads(valid_completion)
                            completion['outputs'][path.name]=publication.file_identity(path)
                            completion_path.write_bytes(publication.encoded(completion)+b'\n')
                            try:
                                with patch('ioscoverage.analysis.android.analyzer.sync_result') as sync:
                                    outcome=self._wait_for_attempt(scheduler,replay.cycle)
                                self.assertEqual(outcome['status'],'failed')
                                self.assertEqual(outcome['error_code'],'android_input_or_mapping_invalid')
                                self.assertEqual(outcome['latest_success_generation'],1)
                                self.assertEqual(reader.get_report(replay.cycle),previous_report)
                                sync.assert_not_called()
                            finally:
                                path.write_bytes(original)
                                completion_path.write_bytes(valid_completion)
                outcome=self._wait_for_attempt(scheduler,replay.cycle)
                self.assertEqual(outcome['status'],'succeeded')
                self.assertEqual(outcome['latest_success_generation'],outcome['completed_generation'])
                report = reader.get_report(replay.cycle)
                self.assertEqual(report['cycle_input_set_sha256'], current.name)
                [source] = report['build_source_files']
                detail = reader.get_file(replay.cycle, source['file_id'])
                self.assertEqual(detail['file'], source)
                self.assertEqual(detail['generation'], outcome['latest_success_generation'])
                self.assertEqual(
                    [(line['new_line_number'], line['state']) for line in detail['lines']],
                    [(1, 'covered'), (2, 'uncovered'), (3, 'not_measurable')],
                )
                self.assertEqual(results_path.read_bytes(),valid_results)
                self.assertEqual(completion_path.read_bytes(),valid_completion)
            finally:
                self.assertTrue(scheduler.shutdown())

    def _wait_for_attempt(self,scheduler,cycle_id):
        """Request a replay and wait for its terminal state in the real state store."""
        generation=scheduler.request_analysis(cycle_id,'manual_retry')['requested_generation']
        deadline=time.monotonic()+3
        while time.monotonic()<deadline:
            state=scheduler.get_state(cycle_id)
            if state['completed_generation']==generation:
                return state
            time.sleep(0.01)
        self.fail('Android replay generation did not finish')
