"""Lossless method structures retain proofs and fail closed at storage boundaries."""

import sqlite3
import base64
import errno
import gzip
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from ioscoverage.analysis.android import structure_storage as storage
from ioscoverage.analysis.android.publication import publish, write, encoded, identity, file_identity
from ioscoverage.analysis.android.structure import methods
from ioscoverage.storage.reports import CoverageReportStore, CoverageReportError


class AndroidStructureStorageTests(unittest.TestCase):
    def setUp(self):
        """Use private staged outputs; never modify a completed or accepted input."""
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.staging = self.root/'staging'
        self.staging.mkdir()
        self.path = self.staging/'method-structure.tsv'
        method = base64.b64encode('sample()I'.encode()).decode()
        self.text = (f'M\tOwner\t{method}\t9\t\nI\tOwner\t{method}\t0\t1\tAAAAAw==\t0\n'
                     f'R\tOwner\t{method}\t0\t1\nD\tOwner\t{method}\t0\t0\n'
                     f'E\tOwner\t{method}\t0\t0\tnormal\nG\tOwner\t{method}\tbudget\n')
        self.path.write_text(self.text)

    def test_exact_graph_and_logical_bytes_with_physical_completion(self):
        """All operands, flow fields and original bytes survive the real publisher."""
        expected = methods(self.path)
        storage.compress(self.path)
        self.assertFalse(self.path.exists())
        self.assertEqual(methods(self.path), expected)
        packed = self.path.with_suffix('.tsv.gz')
        descriptor = self.path.with_suffix('.tsv.storage.json')
        self.assertEqual(gzip.decompress(packed.read_bytes()), self.text.encode())
        self.assertEqual(json.loads(descriptor.read_bytes())['logical_sha256'],
                         hashlib.sha256(self.text.encode()).hexdigest())
        destination = self.root/'completed'
        publish(self.staging, destination, 'cycle_input_set_sha256', 'a'*64)
        store = CoverageReportStore(self.root, None)
        completion = store._validate_result_directory(destination, 'complete.json', 'cycle_input_set_sha256', 'a'*64)
        self.assertEqual(completion['outputs']['method-structure.tsv.gz'],
                         dict(size=len(packed_bytes := (destination/packed.name).read_bytes()),
                              sha256=hashlib.sha256(packed_bytes).hexdigest()))
        for filename in (packed.name, descriptor.name):
            target = destination/filename
            before = target.read_bytes()
            target.write_bytes(before + b'changed')
            with self.assertRaises(CoverageReportError):
                store._validate_result_directory(destination, 'complete.json', 'cycle_input_set_sha256', 'a'*64)
            target.write_bytes(before)

    def test_corruption_truncation_and_missing_objects_never_return_a_graph(self):
        """Logical SHA, declared bounds and gzip trailer are independent gates."""
        storage.compress(self.path)
        packed = self.path.with_suffix('.tsv.gz')
        descriptor = self.path.with_suffix('.tsv.storage.json')
        original, metadata = packed.read_bytes(), descriptor.read_bytes()
        for payload in (original[:-8], original[:-1], original[:12] + bytes([original[12] ^ 255]) + original[13:]):
            packed.write_bytes(payload)
            with self.assertRaises((ValueError, OSError, EOFError)):
                methods(self.path)
        packed.write_bytes(original)
        for changes in (dict(logical_size=1), dict(logical_size=len(self.text)+1),
                        dict(logical_sha256='0'*64), dict(schema_version=2),
                        dict(schema_version=True), dict(logical_size=True), dict(format='future')):
            document = {**json.loads(metadata), **changes}
            descriptor.write_text(json.dumps(document))
            with self.assertRaises(ValueError):
                methods(self.path)
        descriptor.write_bytes(metadata)
        for target in (packed, descriptor):
            before = target.read_bytes()
            target.unlink()
            with self.assertRaises(ValueError):
                methods(self.path)
            target.write_bytes(before)

    def test_legacy_ambiguity_symlinks_and_capacity_bounds(self):
        """Legacy input still reads; mixed formats and escaping links fail closed."""
        self.assertEqual(methods(self.path), methods(self.text))
        storage.compress(self.path)
        self.path.write_text(self.text)
        with self.assertRaises(ValueError):
            methods(self.path)
        self.path.unlink()
        self.path.symlink_to(self.root/'missing')
        with self.assertRaises(ValueError):
            methods(self.path)
        self.path.unlink()
        with patch.object(storage, 'MAX_LOGICAL_BYTES', 1):
            with self.assertRaises(ValueError):
                methods(self.path)
        with patch.object(storage, 'MAX_ROW_BYTES', 8):
            with self.assertRaises(ValueError):
                methods(self.path)

    def test_failures_leave_original_and_previous_success_intact(self):
        """Disk-full or interrupted encoding cannot publish or remove old evidence."""
        old = self.root/'old-success'
        old.write_bytes(b'previous completion')
        for boundary in ('gzip.GzipFile.write', 'os.fsync', 'write'):
            with self.subTest(boundary=boundary):
                for extra in self.staging.glob('*.gz'):
                    extra.unlink()
                for extra in self.staging.glob('*.json'):
                    extra.unlink()
                with patch('ioscoverage.analysis.android.structure_storage.' + boundary,
                           side_effect=OSError(errno.ENOSPC, 'injected')):
                    with self.assertRaises(OSError):
                        storage.compress(self.path)
                self.assertEqual(self.path.read_text(), self.text)
                self.assertEqual(old.read_bytes(), b'previous completion')
                self.assertFalse((self.staging/'complete.json').exists())

    def test_published_compressed_independent_is_consumed_by_formal_history(self):
        """Real historical reads preserve raw counters, completion SHA and owner gates."""
        from ioscoverage.analysis.android.history import inherit, publish_snapshots
        from ioscoverage.analysis.android.lines import normalize

        source = b'class Owner { static int sample() { return 0; } }\n'
        source_sha = hashlib.sha256(source).hexdigest()

        def bundle(root='main', class_module=':app', source_module=':app'):
            """Bind identical source bytes with independently varied ownership fields."""
            return {'source':source,
                'source-index.json':encoded(dict(roots=[dict(source_root_id=root,kind='main')],
                    files=[dict(source_root_id=root,path='Owner.java',module_id=source_module,
                                archive_path='source',sha256=source_sha)])),
                'class-index.json':encoded(dict(classes=[dict(name='Owner',source_status='bound',
                    source_root_id=root,source_path='Owner.java',module_id=class_module,
                    class_id='1',sha256='d'*64)]))}

        method = base64.b64encode(b'sample()I').decode()
        structure = (f'M\tOwner\t{method}\t9\t\n'
                     f'I\tOwner\t{method}\t0\t1\tAAAAAw==\t0\n'
                     f'I\tOwner\t{method}\t1\t1\tAAAArA==\t1\n'
                     f'R\tOwner\t{method}\t0\t1\nR\tOwner\t{method}\t1\t1\n'
                     f'D\tOwner\t{method}\t1\t0\nE\tOwner\t{method}\t0\t1\tnormal\n')
        metadata = 'Owner\tT3duZXIuamF2YQ==\t\n'
        header = 'class\tsource\tmethod\tline\tcovered\tmissed\n'
        old_bundle = bundle()
        old_raw = normalize(old_bundle,header+'Owner\tOwner.java\tsample()I\t1\t2\t0\n',metadata,())
        cycle, build_id = str(uuid.uuid4()), str(uuid.uuid4())
        inputs = dict(cycle_id=cycle,build_id=build_id,independent=True,structure_storage=storage.FORMAT)
        input_sha = identity(inputs)
        staging = self.root/'historical-staging'
        engine = staging/'engine'
        engine.mkdir(parents=True)
        (engine/'method-structure.tsv').write_text(structure)
        (engine/'class-metadata.tsv').write_text(metadata)
        for name in ('source-index.json','class-index.json'):
            write(staging/name,json.loads(old_bundle[name]))
        write(staging/'inputs.json',inputs)
        write(staging/'line-evidence.json',dict(schema_version=1,coverage_engine='jacoco',
                                               lines=old_raw,instrumentation_exclusions=[]))
        publish_snapshots(staging,old_bundle)
        storage.compress(engine/'method-structure.tsv')
        directory = self.root/'analysis/android-build'/cycle/build_id/input_sha
        publish(staging,directory,'cycle_input_set_sha256',input_sha)
        CoverageReportStore(self.root/'analysis',None)._validate_result_directory(
            directory,'complete.json','cycle_input_set_sha256',input_sha)
        completion = file_identity(directory/'complete.json')
        historical = [dict(directory=directory,build_id=build_id,git_sha='b'*40,
                           input_sha=input_sha,completion_sha=completion['sha256'])]
        self.assertFalse((directory/'engine/method-structure.tsv').exists())
        self.assertTrue((directory/'engine/method-structure.tsv.gz').is_file())
        self.path.write_text(structure)

        for owner, expected in (({},'covered'), ({'root':'other'},'uncovered'),
                                ({'class_module':':other'},'uncovered'),
                                ({'source_module':':other'},'uncovered')):
            with self.subTest(owner=owner):
                current_bundle = bundle(**owner)
                raw = normalize(current_bundle,header+'Owner\tOwner.java\tsample()I\t1\t1\t1\n',metadata,())
                before = encoded(raw)
                formal, = inherit(current_bundle,raw,self.path,historical,metadata)
                self.assertEqual(formal['state'],expected)
                self.assertEqual(encoded(raw),before)
                self.assertEqual(raw[0]['state'],'uncovered')
                self.assertEqual((formal['covered'],formal['missed']),(1,1))
                self.assertEqual({k:formal[k] for k in raw[0] if k!='state'},
                                 {k:v for k,v in raw[0].items() if k!='state'})
                resolution = formal['history_resolutions'][0]['resolution']
                if expected == 'covered':
                    proof, = formal['historical_evidence']
                    self.assertEqual(resolution,proof)
                    self.assertEqual(proof['proof'],'unchanged_method')
                    self.assertEqual(proof['build_id'],build_id)
                    self.assertEqual(proof['git_sha'],'b'*40)
                    self.assertEqual(proof['input_set_sha256'],input_sha)
                    self.assertEqual(proof['completion_sha256'],completion['sha256'])
                    self.assertEqual(len(proof['completion_sha256']),64)
                    self.assertNotEqual(proof['completion_sha256'],input_sha)
                    self.assertEqual((proof['source_root_id'],proof['path'],proof['historical_line']),
                                     ('main','Owner.java',1))
                else:
                    self.assertNotIn('historical_evidence',formal)
                    self.assertEqual(resolution['reason'],'no_applicable_compiler_proof')
        self.assertEqual(file_identity(directory/'complete.json'),completion)

    def test_codec_chunk_boundaries_preserve_unicode_and_exact_row_limits(self):
        """Chunk splits, CRLF and a final unterminated row preserve exact logical bytes."""
        for index, ending in enumerate(('\n','\r\n','')):
            with self.subTest(ending=ending):
                directory = self.root/str(index)
                directory.mkdir()
                path = directory/'method-structure.tsv'
                text = self.text.replace('Owner','拥有者')
                raw = text.replace('\n',ending).encode() if ending else text.rstrip('\n').encode()
                path.write_bytes(raw)
                expected = methods(path)
                row_limit = max(len(row) for row in raw.splitlines(keepends=True))
                with patch.object(storage,'CHUNK_BYTES',7), \
                     patch.object(storage,'MAX_ROW_BYTES',row_limit-1):
                    with self.assertRaises(ValueError):
                        storage.compress(path)
                self.assertEqual(path.read_bytes(),raw)
                path.with_suffix('.tsv.gz').unlink()
                with patch.object(storage,'CHUNK_BYTES',7), \
                     patch.object(storage,'MAX_ROW_BYTES',row_limit), \
                     patch.object(storage,'MAX_LOGICAL_BYTES',len(raw)):
                    storage.compress(path)
                    self.assertEqual(methods(path),expected)
                self.assertEqual(gzip.decompress(path.with_suffix('.tsv.gz').read_bytes()),raw)
                descriptor = json.loads(path.with_suffix('.tsv.storage.json').read_bytes())
                self.assertEqual(descriptor['logical_size'],len(raw))
                self.assertEqual(descriptor['logical_sha256'],hashlib.sha256(raw).hexdigest())

    def test_invalid_utf8_and_oversized_descriptor_are_rejected(self):
        """An intact gzip cannot bypass UTF-8 decoding or the descriptor read bound."""
        self.path.write_bytes(self.text.encode()+b'\xff\n')
        storage.compress(self.path)
        with self.assertRaises(UnicodeDecodeError):
            methods(self.path)
        descriptor = self.path.with_suffix('.tsv.storage.json')
        descriptor.write_bytes(descriptor.read_bytes()+b' '*4096)
        with self.assertRaises(ValueError):
            methods(self.path)

    def test_analyzer_versions_publishes_and_recovers_without_rerunning_helper(self):
        """Exercise production publication; substitute only archive/tool/diff boundaries."""
        self._assert_analyzer_publication_and_replay()

    def test_android_input_wait_uses_completed_engine_pass_for_upload_and_manual_retry(self):
        """JaCoCo success and failure have the same display semantics for both triggers."""
        self._assert_analyzer_publication_and_replay(waiting_display=True)

    def test_stream_failure_preserves_success_and_recovers_without_java(self):
        """Fail fsync in the real streamed producer, retaining the prior publication."""
        self._assert_analyzer_publication_and_replay(formal_stream_failure=True)

    def test_formal_reuses_raw_larger_than_report_metadata_limit(self):
        """Large completed raw supports formal publication, recovery and replay."""
        from ioscoverage.storage.reports import MAX_REPORT_JSON_BYTES
        self._assert_analyzer_publication_and_replay(MAX_REPORT_JSON_BYTES+1)

    def test_nonzero_helper_exit_retains_command_evidence(self):
        """Keep the rejected attempt’s Java command, then allow an exact retry."""
        self._assert_analyzer_publication_and_replay(helper_exit=7)

    def test_missing_or_malformed_intermediates_fail_before_success(self):
        """Consumption must finish before a trimmed completion can be issued."""
        for name in ('method-lines.tsv','jacoco.xml'):
            for damage in ('missing','truncate','corrupt'):
                with self.subTest(name=name,damage=damage):
                    self._assert_analyzer_publication_and_replay(damaged=(name,damage))

    def test_raw_stream_failure_preserves_success_and_retry_recomputes_only_raw(self):
        """An incomplete raw fsync cannot publish a completion or revoke old success."""
        self._assert_analyzer_publication_and_replay(raw_stream_failure=True)

    def test_source_projection_replay_and_writer_rollback(self):
        """Publish and replay a projection larger than the ordinary report JSON limit."""
        from ioscoverage.analysis.android.build_sources import OUTPUT
        from ioscoverage.storage.reports import MAX_REPORT_JSON_BYTES

        def write_large_projection(path, value):
            write(path, value)
            if path.name == OUTPUT:
                # Extend valid JSON without changing its logical proof or the
                # fixture's source coordinates. Publication binds these bytes.
                padding = b' ' * (1024 * 1024)
                with path.open('ab') as stream:
                    while stream.tell() <= MAX_REPORT_JSON_BYTES:
                        stream.write(padding)

        with patch('ioscoverage.analysis.android.build_sources.write', side_effect=write_large_projection):
            self._assert_analyzer_publication_and_replay(source_projection=True)

    def _assert_analyzer_publication_and_replay(self, raw_size=None, damaged=None, formal_stream_failure=False,
                                                raw_stream_failure=False, source_projection=False, helper_exit=0,
                                                waiting_display=False):
        """Run publication/recovery with ordinary, oversized or failed-stream evidence."""
        from ioscoverage.analysis.android.analyzer import AndroidCycleAnalyzer
        from ioscoverage.analysis.command_runner import EvidenceCommandRunner
        from ioscoverage.analysis.single_build.analyzer import AnalysisConfiguration
        from ioscoverage.analysis.orchestrator import CycleAnalysisOrchestrationError
        cycle, build_id, run_id = (str(uuid.uuid4()) for _ in range(3))
        data = self.root/'data'
        build_dir = data/'cycles'/cycle/'builds'/build_id
        artifacts = build_dir/'artifacts'
        artifacts.mkdir(parents=True)
        manifest = dict(schema_version=2, platform='android', coverage_engine='jacoco',
                        build_id=build_id, cycle_id=cycle, git_sha='b'*40, target_sha_at_build='c'*40,
                        merge_base_sha='c'*40, variant='debug', application_id='fixture', jacoco_version='0.8.16')
        (artifacts/'bundle.zip').write_bytes(b'archive boundary fixture')
        manifest['artifacts'] = dict(analysis_bundle=dict(filename='bundle.zip', **file_identity(artifacts/'bundle.zip')))
        write(build_dir/'manifest.json', manifest)
        metadata = {k:manifest[k] for k in ('schema_version','platform','build_id','cycle_id','variant','application_id','jacoco_version')}
        run_dir = data/'cycles'/cycle/'runs'/run_id
        run_dir.mkdir(parents=True)
        write(run_dir/'metadata.json', metadata)
        (run_dir/'payload.exec').write_bytes(b'accepted immutable exec boundary')
        payload = file_identity(run_dir/'payload.exec')
        build = dict(id=build_id, artifact_state='ready', git_sha=manifest['git_sha'], created_at='2026-01-01',
                     platform='android', coverage_engine='jacoco', manifest_json=encoded(manifest).decode(), manifest_sha256=identity(manifest))
        run = dict(id=run_id, cycle_id=cycle, build_id=build_id, state='uploaded', analyzable=True,
                   error_message=None, metadata_json=encoded(metadata).decode(), metadata_sha256=identity(metadata),
                   payload_sha256=payload['sha256'], payload_size=payload['size'])
        source = b'class Owner { int sample() { return 0; } }\n'
        bundle = {'source':source, 'class':b'class boundary fixture',
            'source-index.json':encoded(dict(roots=[dict(source_root_id='main',kind='main')], files=[dict(
                source_root_id='main',path='Owner.java',module_id=':app',archive_path='source',sha256=hashlib.sha256(source).hexdigest())])),
            'class-index.json':encoded(dict(classes=[dict(name='Owner',archive_path='class',source_status='bound',
                source_root_id='main',source_path='Owner.java',module_id=':app',class_id='1',sha256='d'*64)])),
            'build-chain.json':encoded(dict(instrumentation_exclusions={}))}
        config = AnalysisConfiguration(self.root/'instance/db', data, self.root/'analysis/single-build')
        config.database_path.parent.mkdir(parents=True, exist_ok=True)
        sqlite3.connect(config.database_path).close()
        from ioscoverage.analysis.android.measurability import create
        from ioscoverage.storage.android_measurability import publish_context, bind_build
        context = create(project='fixture',git_sha=manifest['git_sha'],variant=manifest['variant'],manifest_sha256=identity(manifest))
        context_reference = publish_context(self.root/'analysis',cycle,context)
        bind_build(self.root/'analysis',cycle,build_id,(),context_reference)
        analyzer = AndroidCycleAnalyzer(config)
        snapshot = dict(cycle=dict(id=cycle,head_sha=manifest['git_sha'],project='fixture'), builds=[build],runs=[run])
        def helper(runner, label, arguments, **kwargs):
            """Emit a small valid graph and counter stream without compiling a fixture."""
            runner.records.append(dict(label=label,exit_code=helper_exit))
            if helper_exit:
                return SimpleNamespace(returncode=helper_exit)
            engine = Path(arguments[7])
            engine.mkdir()
            if '--skip-method-structure' not in arguments:
                (engine/'method-structure.tsv').write_text(self.text)
            (engine/'class-metadata.tsv').write_text('Owner\tT3duZXIuamF2YQ==\t\n')
            (engine/'method-lines.tsv').write_text('class\tsource\tmethod\tline\tcovered\tmissed\nOwner\tOwner.java\tsample()I\t1\t1\t0\n')
            (engine/'jacoco.xml').write_text('<report><package name=""><class name="Owner"><method name="sample" desc="()I"><counter type="INSTRUCTION" covered="1" missed="0"/></method></class></package></report>')
            (engine/'merged.exec').write_bytes(b'merged exec fixture')
            if damaged:
                name,damage = damaged
                path = engine/name
                if damage=='missing':path.unlink()
                elif damage=='truncate':path.write_bytes(path.read_bytes()[:8])
                else:path.write_bytes(b'corrupt')
            return SimpleNamespace(returncode=0)
        def write_output(path, value):
            """Pad only private staged raw before completion binds its exact bytes."""
            write(path,value)
            if raw_size is not None and path.name == 'line-evidence.json':
                remaining = raw_size-path.stat().st_size
                self.assertGreater(remaining,0)
                with path.open('ab') as output:
                    while remaining:
                        block = min(remaining,1024*1024)
                        output.write(b' '*block)
                        remaining -= block
        from ioscoverage.storage.android_raw import write as raw_write,load as raw_load
        def write_raw_output(path, inputs, value):
            """Retain the capacity probe at the versioned raw writer boundary."""
            raw_write(path,inputs,value)
            if raw_size is not None:
                with path.open('ab') as output:
                    remaining = raw_size-path.stat().st_size
                    while remaining > 0:
                        block = min(remaining,1024*1024)
                        output.write(b' '*block)
                        remaining -= block
        with patch('ioscoverage.analysis.android.analyzer.toolchain.load', return_value=(Path('/fixture/java'),Path('/fixture/helper'),dict(jacoco_version='0.8.16'))), \
             patch('ioscoverage.analysis.android.analyzer.validate_bundle'), \
             patch('ioscoverage.analysis.android.analyzer.read_archive',return_value=bundle), \
             patch.object(config.__class__, 'project_repository',return_value=None), \
             patch('ioscoverage.analysis.android.analyzer.write',side_effect=write_output), \
             patch('ioscoverage.storage.android_raw.write',side_effect=write_raw_output), \
             patch.object(analyzer, '_diff',return_value=([],dict(covered=0,measurable=0),[])), \
             patch.object(EvidenceCommandRunner, 'run',autospec=True,side_effect=helper) as invoked:
            if damaged or helper_exit:
                failed_root = self.root/'analysis/.failed'
                previous_commands = set(failed_root.glob('*/commands.json'))
                with self.assertRaises(CycleAnalysisOrchestrationError) as failure:
                    analyzer._analyze(snapshot,independent=True)
                self.assertEqual(failure.exception.code,
                    'android_helper_failed' if helper_exit else 'android_input_or_mapping_invalid')
                self.assertFalse(list((self.root/'analysis/android-build'/cycle).glob('*/*/complete.json')))
                commands, = set(failed_root.glob('*/commands.json')) - previous_commands
                self.assertEqual(json.loads(commands.read_bytes()),[dict(label='jacoco',exit_code=helper_exit)])
                if not helper_exit:
                    self.assertEqual((commands.parent/'engine/merged.exec').read_bytes(),b'merged exec fixture')
                damaged = None
                helper_exit = 0
                invoked.reset_mock()
            with patch.object(analyzer,'_diff',side_effect=AssertionError('independent diff ran')), \
                    patch('ioscoverage.analysis.android.analyzer.publish_sources',side_effect=AssertionError('independent source presentation ran')):
                independent = analyzer._analyze(snapshot,independent=True)
            if waiting_display:
                self._assert_android_input_wait(analyzer, snapshot, config)
                return
            for name in ('formal-line-evidence.json','cumulative-line-coverage.json','build-source-files'):
                self.assertFalse((independent.output_directory/name).exists())
            for name in ('lines','per_file','changed_line_coverage_percent','build_source_files'):
                self.assertNotIn(name,independent.summary)
            self.assertEqual(json.loads((independent.output_directory/'inputs.json').read_bytes())['structure_storage'], storage.FORMAT)
            commands = json.loads((independent.output_directory/'commands.json').read_bytes())
            self.assertEqual(commands[0]['merged_exec'],
                dict(size=len(b'merged exec fixture'),sha256=hashlib.sha256(b'merged exec fixture').hexdigest()))
            self.assertEqual(commands[0]['fixed_graph_clone'], dict(
                outcome='no_candidate' if sys.platform == 'darwin' else 'unsupported', rejected_candidates=0))
            from ioscoverage.storage.android_fixed_contract import resolve as resolve_fixed
            independent_inputs = json.loads((independent.output_directory/'inputs.json').read_bytes())
            independent_outputs = json.loads((independent.output_directory/'complete.json').read_bytes())['outputs']
            fixed = resolve_fixed(CoverageReportStore(self.root/'analysis',None),independent.output_directory,independent_inputs,independent_outputs)
            self.assertEqual(methods(fixed['directory']/'engine/method-structure.tsv'), methods(self.text))
            self.assertFalse((independent.output_directory/'engine/method-structure.tsv.gz').exists())
            if raw_size is not None:
                raw_path = independent.output_directory/'line-evidence.json'
                self.assertEqual(raw_path.stat().st_size,raw_size)
                with self.assertRaises(CoverageReportError) as bounded:
                    CoverageReportStore(self.root/'analysis',None)._load_json(raw_path)
                self.assertEqual(bounded.exception.code,'report_file_too_large')
            failed_before = set((self.root/'analysis/.failed').glob('*'))
            self.assertTrue(analyzer._analyze(snapshot,independent=True).idempotent_replay)
            self.assertEqual(set((self.root/'analysis/.failed').glob('*')),failed_before)
            self.assertFalse(list((self.root/'analysis/.staging').iterdir()))
            with patch.object(analyzer,'_finish',side_effect=OSError('post Cycle publication interruption')), \
                    patch('ioscoverage.storage.android_formal_evidence.encode',side_effect=AssertionError('production materialized overlay')):
                with self.assertRaises(CycleAnalysisOrchestrationError) as interrupted:
                    analyzer._analyze(snapshot)
            self.assertIsInstance(interrupted.exception.__cause__,OSError)
            formal_directories = list((self.root/'analysis/cycle-coverage'/cycle/build_id).glob('*/complete.json'))
            self.assertEqual(len(formal_directories),1)
            formal_directory = formal_directories[0].parent
            self.assertFalse((formal_directory/'line-evidence.json').exists())
            from ioscoverage.storage.android_formal_contract import DELTA_FORMAT,is_fixed_output,resolve
            from ioscoverage.storage.android_formal_evidence import load as load_formal,OUTPUT
            formal_outputs = json.loads((formal_directory/'complete.json').read_bytes())['outputs']
            self.assertFalse(any(is_fixed_output(name) for name in formal_outputs))
            self.assertFalse(any(is_fixed_output(p.relative_to(formal_directory).as_posix())
                for p in formal_directory.rglob('*')))
            self.assertEqual(json.loads((formal_directory/'inputs.json').read_bytes())['formal_format'],DELTA_FORMAT)
            self.assertIn('source-classification.json',formal_outputs)
            formal_inputs = json.loads((formal_directory/'inputs.json').read_bytes())
            from ioscoverage.storage.android_independent_contract import TRIMMED_INTERMEDIATE_STORAGE,CONSUMED_OUTPUTS,MERGED_EXEC
            for directory in (independent.output_directory,formal_directory):
                self.assertEqual(json.loads((directory/'inputs.json').read_bytes())['intermediate_storage'],TRIMMED_INTERMEDIATE_STORAGE)
                complete = json.loads((directory/'complete.json').read_bytes())
                for name in CONSUMED_OUTPUTS | {MERGED_EXEC}:
                    self.assertNotIn(name,complete['outputs'])
                    self.assertFalse((directory/name).exists())
            self.assertEqual(formal_inputs['current_raw']['export'],file_identity(independent.output_directory/'line-evidence.json'))
            self.assertFalse((formal_directory/'formal-line-evidence.json').exists())
            self.assertIn(OUTPUT,formal_outputs)
            store = CoverageReportStore(self.root/'analysis',None)
            self.assertEqual(load_formal(store,formal_directory,formal_inputs,resolve(store,formal_inputs),expand=True)['lines'],
                raw_load(independent.output_directory/'line-evidence.json',independent_inputs,
                    expected=independent_outputs['line-evidence.json'])['lines'])
            helper_count = invoked.call_count
            self.assertEqual(helper_count,1)
            result = analyzer._analyze(snapshot)
            self.assertEqual(invoked.call_count, helper_count)
            failed_before = set((self.root/'analysis/.failed').glob('*'))
            self.assertTrue(analyzer._analyze(snapshot).idempotent_replay)
            self.assertEqual(invoked.call_count, helper_count)
            self.assertEqual(set((self.root/'analysis/.failed').glob('*')),failed_before)
            self.assertFalse(list((self.root/'analysis/.staging').iterdir()))
            CoverageReportStore(self.root/'analysis',None)._validate_result_directory(
                result.output_directory,'complete.json','orchestration_input_sha256',result.orchestration_input_sha256)
            self.assertEqual((run_dir/'payload.exec').read_bytes(), b'accepted immutable exec boundary')
            if source_projection:
                self._assert_source_projection(analyzer, snapshot, result, formal_directory,
                                               formal_inputs, invoked)
                return
            old_completion = file_identity(independent.output_directory/'complete.json')
            old_formal = file_identity(result.output_directory/'complete.json')
            late_id = str(uuid.uuid4())
            late_dir = data/'cycles'/cycle/'runs'/late_id
            late_dir.mkdir()
            late_metadata = dict(metadata,run_id=late_id)
            write(late_dir/'metadata.json',late_metadata)
            (late_dir/'payload.exec').write_bytes((run_dir/'payload.exec').read_bytes())
            later = dict(snapshot,runs=[run,dict(run,id=late_id,
                metadata_json=encoded(late_metadata).decode(),metadata_sha256=identity(late_metadata))])
            if raw_stream_failure:
                from ioscoverage.storage import android_raw
                original_write = android_raw.write
                def fail_raw(*args):
                    """Fail only this raw stream's final fsync, after complete serialization."""
                    with patch.object(android_raw.os,'fsync',side_effect=OSError('injected raw fsync')):
                        original_write(*args)
                completed_before = set((self.root/'analysis/android-build').glob('*/*/*/complete.json'))
                with patch.object(android_raw,'write',side_effect=fail_raw):
                    with self.assertRaises(CycleAnalysisOrchestrationError) as failed_raw:
                        analyzer.analyze(later)
                self.assertIsInstance(failed_raw.exception.__cause__,OSError)
                self.assertEqual(set((self.root/'analysis/android-build').glob('*/*/*/complete.json')),completed_before)
                self.assertEqual(file_identity(result.output_directory/'complete.json'),old_formal)
                self.assertEqual(file_identity(independent.output_directory/'complete.json'),old_completion)
                self.assertEqual((late_dir/'payload.exec').read_bytes(),b'accepted immutable exec boundary')
                self.assertTrue(list((self.root/'analysis/.failed').glob('*/line-evidence.json')))
                failed_root = self.root/'analysis/.failed'
                attempts = set(failed_root.iterdir())
                with patch('ioscoverage.analysis.android.analyzer.publish',side_effect=OSError('before rename')):
                    with self.assertRaises(CycleAnalysisOrchestrationError):
                        analyzer.analyze(later)
                failed, = set(failed_root.iterdir()) - attempts
                self.assertFalse((failed/MERGED_EXEC).exists())
                self.assertTrue((failed/'fixed-reference.json').is_file())
                self.assertEqual(json.loads((failed/'commands.json').read_bytes())[0]['merged_exec'],
                    commands[0]['merged_exec'])
                self.assertEqual(set((self.root/'analysis/android-build').glob('*/*/*/complete.json')),completed_before)
            absent = dict(later,cycle=dict(snapshot['cycle'],head_sha='e'*40))
            with self.assertRaises(CycleAnalysisOrchestrationError) as failed:
                analyzer.analyze(absent)
            self.assertEqual(failed.exception.code, 'current_build_not_found')
            self.assertEqual(failed.exception.stage, 'input_readiness')
            self.assertIn('--skip-method-structure',invoked.call_args.args[2])
            self.assertEqual(file_identity(result.output_directory/'complete.json'),old_formal)
            if formal_stream_failure:
                from ioscoverage.storage import android_formal_evidence as codec
                stream_write = codec.write
                def fail_stream(*args):
                    """Inject only the overlay fsync, after unrelated files are durable."""
                    with patch.object(codec.os,'fsync',side_effect=OSError('injected stream fsync')):
                        stream_write(*args)
                completed_before = set((self.root/'analysis/cycle-coverage').glob('*/*/*/complete.json'))
                helper_before = invoked.call_count
                with patch.object(codec,'write',side_effect=fail_stream):
                    with self.assertRaises(CycleAnalysisOrchestrationError) as failed_stream:
                        analyzer.analyze(later)
                self.assertIsInstance(failed_stream.exception.__cause__,OSError)
                self.assertEqual(invoked.call_count,helper_before)
                self.assertEqual(set((self.root/'analysis/cycle-coverage').glob('*/*/*/complete.json')),completed_before)
                self.assertEqual(file_identity(result.output_directory/'complete.json'),old_formal)
                self.assertTrue(list((self.root/'analysis/.failed').glob('*/formal-evidence-delta.json')))
            updated = analyzer.analyze(later)
            self.assertNotEqual(updated.orchestration_input_sha256,result.orchestration_input_sha256)
            self.assertEqual(file_identity(independent.output_directory/'complete.json'),old_completion)
            self.assertEqual(file_identity(result.output_directory/'complete.json'),old_formal)
            self.assertEqual(len(list((self.root/'analysis/android-build'/cycle/build_id).glob('*/complete.json'))),2)


    def _assert_android_input_wait(self, analyzer, snapshot, config):
        """Use real Android publication/reader, SQLite and scheduler around controlled tools."""
        from ioscoverage.analysis.orchestrator import CycleAnalysisOrchestrationError
        from ioscoverage.analysis.scheduler import AnalysisScheduler
        from ioscoverage.storage.analysis_state import AnalysisStateStore
        from ioscoverage.storage.android_evidence import references, load
        from ioscoverage.server.analysis_display import analysis_display_status

        cycle = snapshot['cycle']['id']
        run = snapshot['runs'][0]['id']
        with sqlite3.connect(config.database_path) as connection:
            connection.execute('CREATE TABLE coverage_cycles (id TEXT PRIMARY KEY)')
            connection.execute('INSERT INTO coverage_cycles VALUES (?)', (cycle,))
        states = AnalysisStateStore(config.database_path)
        absent = dict(snapshot, cycle=dict(snapshot['cycle'], head_sha='e'*40))
        current = absent
        scheduler = AnalysisScheduler(states, lambda: SimpleNamespace(analyze=lambda _: analyzer.analyze(current)))
        scheduler.start()
        generation = 0

        def attempt(trigger):
            """Wait for one actual durable attempt before changing the next snapshot."""
            nonlocal generation
            generation += 1
            scheduler.request_analysis(cycle, trigger, run if trigger == 'run_uploaded' else None)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                state = states.get_state(cycle)
                if state['completed_generation'] == generation:
                    return state
                time.sleep(.01)
            self.fail('Android input-readiness attempt did not finish')

        try:
            for trigger in ('run_uploaded', 'manual_retry'):
                state = attempt(trigger)
                self.assertEqual((state['error_stage'], state['error_code']),
                                 ('input_readiness', 'current_build_not_found'))
                coverage = SimpleNamespace(get_current_build_readiness=lambda _: 'waiting_build')
                self.assertEqual(analysis_display_status(state, coverage), 'waiting_build')
            store = CoverageReportStore(self.root/'analysis', states)
            evidence = [load(store, cycle, ref) for ref in references(store.analysis_root, cycle)]
            self.assertTrue(any(run in [r['id'] for r in item['inputs']['runs']] for item in evidence))
            self.assertFalse((store.analysis_root/'build-evidence').exists())
            # A ready but untested new head is also certified only after old evidence succeeds.
            newer_manifest = dict(json.loads(snapshot['builds'][0]['manifest_json']),
                                  build_id=str(uuid.uuid4()), git_sha='e'*40)
            newer = dict(snapshot['builds'][0], id=newer_manifest['build_id'], git_sha='e'*40,
                         manifest_json=encoded(newer_manifest).decode(), manifest_sha256=identity(newer_manifest),
                         created_at='2026-01-02')
            current = dict(absent, builds=[*snapshot['builds'], newer])
            state = attempt('run_uploaded')
            self.assertEqual((state['error_stage'], state['error_code']),
                             ('input_readiness', 'current_build_has_no_analyzable_runs'))
            self.assertEqual(analysis_display_status(state, SimpleNamespace(
                get_current_build_readiness=lambda _: 'waiting_runs')), 'waiting_runs')
            for trigger in ('run_uploaded', 'manual_retry'):
                with patch.object(analyzer, '_analyze', side_effect=CycleAnalysisOrchestrationError(
                        'android_analysis', 'android_helper_failed', 'controlled helper failure')):
                    state = attempt(trigger)
                self.assertEqual(state['error_code'], 'android_helper_failed')
                self.assertEqual(analysis_display_status(state, coverage), 'failed')
        finally:
            scheduler.shutdown(timeout=5)

    def _assert_source_projection(self, analyzer, snapshot, result, directory, inputs, helper):
        """Verify equivalent detail, immutable replay, and rejection of damaged dependencies."""
        from ioscoverage.analysis.android.build_sources import FORMAT, OUTPUT
        from ioscoverage.analysis.orchestrator import CycleAnalysisOrchestrationError
        from ioscoverage.lifecycle.android_independent_cleanup import AndroidIndependentCleaner
        from ioscoverage.lifecycle.cleanup import _FixedAnalysisState
        from ioscoverage.runtime import RuntimePaths
        from ioscoverage.storage.android_formal_contract import current_inputs, resolve

        self.assertEqual(inputs['source_projection'], FORMAT)
        self.assertTrue((directory / OUTPUT).is_file())
        self.assertFalse((directory / 'build-source-files').exists())
        self.assertNotIn('source_projection', current_inputs(inputs))
        cycle = snapshot['cycle']['id']
        build = snapshot['builds'][0]['id']

        def reader(success):
            return CoverageReportStore(self.root / 'analysis', _FixedAnalysisState(dict(
                cycle_id=cycle, status='succeeded', latest_success_generation=1, latest_success_current_build_id=build,
                latest_success_cycle_input_sha256=success.orchestration_input_sha256,
                latest_success_orchestration_sha256=success.orchestration_input_sha256)))

        projected = reader(result)
        file = projected._load_latest(cycle)['summary']['build_source_files'][0]
        with patch('ioscoverage.analysis.android.measurability.non_executable_lines',
                   side_effect=AssertionError('detail reran the classifier')):
            wanted = projected.get_file(cycle, file['file_id'])
        self.assertEqual(wanted['lines'][0]['instruction_evidence']['covered'], 1)

        with patch('ioscoverage.analysis.android.analyzer.SOURCE_PROJECTION', None):
            materialized = analyzer._analyze(snapshot)
        legacy = reader(materialized)
        self.assertEqual(legacy.get_file(cycle, file['file_id']), wanted)
        old_marker = file_identity(materialized.output_directory / 'complete.json')
        dependency = resolve(projected, inputs)
        source = dependency['fixed_directory'] / 'source-snapshots' / file['source_sha256']
        cleaner = AndroidIndependentCleaner(RuntimePaths.from_root(self.root))
        raw_sha = dependency['reference']['input_set_sha256']
        known = {raw_sha: dependency}
        protected, _ = cleaner._formal_dependencies(cycle, known, {})
        self.assertIn('formal_current_or_recovery', protected[raw_sha])
        for path, replacement in ((directory / OUTPUT, None), (directory / OUTPUT, b'{}'),
                                  (source, None), (source, b'changed'),
                                  (dependency['directory'] / 'line-evidence.json', b'{}')):
            with self.subTest(path=path.name, replacement=replacement):
                before = path.read_bytes()
                try:
                    if replacement is None:
                        path.unlink()
                    else:
                        path.write_bytes(replacement)
                    with self.assertRaises(CoverageReportError):
                        projected.get_file(cycle, file['file_id'])
                    with self.assertRaises(CycleAnalysisOrchestrationError):
                        analyzer._analyze(snapshot)
                    with self.assertRaises((CoverageReportError, ValueError)):
                        cleaner._formal_dependencies(cycle, known, {})
                    self.assertEqual(file_identity(materialized.output_directory / 'complete.json'), old_marker)
                finally:
                    path.write_bytes(before)
                self.assertEqual(legacy.get_file(cycle, file['file_id']), wanted)

        with patch.object(analyzer.__class__, '_finish', wraps=analyzer._finish) as finish:
            self.assertTrue(analyzer._analyze(snapshot).idempotent_replay)
            finish.assert_not_called()
        self.assertEqual(projected.get_file(cycle, file['file_id']), wanted)
        self.assertEqual(helper.call_count, 1)
