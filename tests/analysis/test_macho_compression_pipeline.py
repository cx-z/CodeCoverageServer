"""Actual fresh LLVM merge/export/diff/cumulative analysis of both representations."""

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

from ioscoverage.lifecycle.macho_compression import MachOCompressionMaintenance
from tests.compression_fixture import create_workspace


@unittest.skipUnless(sys.platform == 'darwin', 'requires macOS/Xcode/APFS')
class MachOCompressionPipelineTests(unittest.TestCase):
    """Never reuse a preexisting single-Build result in the paired fresh analyses."""

    def test_fresh_full_pipeline_and_restore_have_identical_complete_coverage_facts(self):
        """Generate native profiles and drive the unchanged full CLI in three fresh runs."""

        with tempfile.TemporaryDirectory() as directory:
            paths, cid, bid = create_workspace(Path(directory))
            configuration=Path(directory)/'deployment.json'
            configuration.write_text(json.dumps(dict(schema_version=2,runtime_root=str(paths.root),enabled_platforms=['ios'])))
            maintenance = MachOCompressionMaintenance(paths)
            facts = []
            for mode in ('plain', 'compressed', 'restored'):
                if mode != 'plain':
                    result = maintenance.run(cid, bid, apply=True, restore=mode=='restored')
                    self.assertEqual(result['status'], 'restored' if mode=='restored' else 'compressed')
                shutil.rmtree(paths.analysis_dir)
                environment = dict(os.environ, PYTHONHASHSEED='0')
                result = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[2]/'analyze_cycle_latest.py'),
                    '--runtime-root',str(paths.root),'--config',str(configuration),'--cycle-id',cid],capture_output=True,text=True,env=environment)
                self.assertEqual(result.returncode,0,result.stdout+result.stderr)
                self.assertFalse(json.loads(result.stdout)['idempotent_replay'])
                content = {}
                for name in ('llvm-cov-export.json','normalized-coverage.json','changed-line-coverage.json',
                             'cumulative-line-coverage.json','mapping-evidence.json'):
                    files = list(paths.analysis_dir.rglob(name))
                    self.assertTrue(files,name)
                    content[name]=sorted(hashlib.sha256(p.read_bytes()).hexdigest() for p in files)
                facts.append(content)
                command = next(paths.analysis_dir.glob('single-build/*/*/commands.json')).read_text()
                self.assertIn('llvm-profdata-merge',command)
                self.assertIn('llvm-cov-export',command)
            self.assertEqual(facts[0],facts[1])
            self.assertEqual(facts[0],facts[2])

    def test_compressed_binary_survives_cleanup_and_next_same_build_run(self):
        """Retained evidence plus a new native profile still completes the real LLVM chain."""

        from ioscoverage.integrations.xcode_artifacts import XcodeArtifactValidator
        from ioscoverage.lifecycle.cleanup import RuntimeDataCleaner
        from ioscoverage.projects import ProjectRegistry
        from ioscoverage.storage.analysis_state import AnalysisStateStore
        from ioscoverage.storage.coverage_store import CoverageStore
        from ioscoverage.storage.retained_evidence import RetainedBuildEvidenceStore
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths, cid, bid = create_workspace(root)
            configuration=root/'deployment.json'
            configuration.write_text(json.dumps(dict(schema_version=2,runtime_root=str(paths.root),enabled_platforms=['ios'])))
            binary = paths.data_dir/'cycles'/cid/'builds'/bid/'artifacts/main_executable.bin'
            expected = hashlib.sha256(binary.read_bytes()).hexdigest()
            self.assertEqual(MachOCompressionMaintenance(paths).run(cid,bid,apply=True)['status'],'compressed')
            command = [sys.executable,str(Path(__file__).resolve().parents[2]/'analyze_cycle_latest.py'),
                       '--runtime-root',str(paths.root),'--config',str(configuration),'--cycle-id',cid]
            def analyze():
                completed = subprocess.run(command,capture_output=True,text=True)
                self.assertEqual(completed.returncode,0,completed.stdout+completed.stderr)
                return json.loads(completed.stdout)
            first = analyze()
            state = AnalysisStateStore(paths.database)
            generation = state.claim(cid)
            self.assertIsNotNone(generation)
            summary = json.loads((Path(first['output_directory'])/'summary.json').read_text())
            state.complete_success(cid,generation,dict(
                orchestration_input_sha256=first['orchestration_input_sha256'],
                cycle_input_set_sha256=first['cycle_input_set_sha256'],current_build_id=bid,
                output_directory=first['output_directory'],summary=summary))
            with sqlite3.connect(paths.database) as connection:
                old_id,raw_metadata = connection.execute('SELECT id,metadata_json FROM runs WHERE build_id=?',(bid,)).fetchone()
            old_payload = paths.data_dir/'cycles'/cid/'runs'/old_id/'payload.profraw'
            RuntimeDataCleaner(paths).run(apply=True)
            self.assertFalse(old_payload.exists())
            self.assertTrue(binary.is_file())
            self.assertTrue(binary.stat().st_flags & 0x20)
            self.assertEqual(hashlib.sha256(binary.read_bytes()).hexdigest(),expected)
            evidence = RetainedBuildEvidenceStore(paths.analysis_dir)
            self.assertTrue(evidence.valid_evidence())
            store = CoverageStore(paths.database,paths.data_dir,ProjectRegistry.load(paths.projects_file),
                                  XcodeArtifactValidator(),retained_evidence_store=evidence)
            metadata = json.loads(raw_metadata)
            metadata.update(run_id=str(uuid.uuid4()),launch_id=str(uuid.uuid4()))
            new_profile = root/'later.profraw'
            subprocess.run([str(root/'fixture.bin'),'branch'],check=True,
                           env=dict(os.environ,LLVM_PROFILE_FILE=str(new_profile)))
            with new_profile.open('rb') as source:
                store.save_run(metadata,hashlib.sha256(new_profile.read_bytes()).hexdigest(),
                               metadata['run_id']+'.profraw',source,1024*1024)
            second = analyze()
            self.assertFalse(second['idempotent_replay'])
            self.assertEqual(second['selected_run_count'],2)
            self.assertNotEqual(second['orchestration_input_sha256'],first['orchestration_input_sha256'])
            self.assertTrue(binary.stat().st_flags & 0x20)
            self.assertFalse(old_payload.exists())
