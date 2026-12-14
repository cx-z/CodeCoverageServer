"""Negative proofs for JVM nonmeasurement, independent from historical hit inheritance."""

import base64
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from ioscoverage.analysis.android.source_classification import classify,verified_lines
from ioscoverage.analysis.mapping.jvm_source_non_executable import compiler_candidates,non_executable_lines
from ioscoverage.analysis.mr_presentation import MergeRequestPresentation


class AndroidSourceClassificationTests(unittest.TestCase):
    def setUp(self):
        """Freeze a source, filtered constructor and measured method independently."""
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.engine = Path(self.temporary.name)
        source = b'package p\nobject Model {\n fun run(): Int {\n  return 1\n }\n}\n'
        self.source = dict(source_root_id='main',path='Model.kt',module_id=':app',
                           archive_path='source',sha256=hashlib.sha256(source).hexdigest())
        self.index = dict(files=[self.source])
        self.bundle = {'source-index.json':json.dumps(self.index).encode(), 'source':source,
            'class-index.json':json.dumps(dict(classes=[dict(name='p/Model',source_status='bound',
                source_root_id='main',source_path='Model.kt',source_mappings={})])).encode()}
        (self.engine/'class-metadata.tsv').write_text('p/Model\t'+base64.b64encode(b'Model.kt').decode()+'\t\n')
        (self.engine/'jacoco.xml').write_text('<report><class name="p/Model"><method name="run" desc="()I">'
            '<counter type="INSTRUCTION" missed="1" covered="1"/></method></class></report>')
        self.structure(4)
        self.evidence = [dict(source_root_id='main',path='Model.kt',line=4,covered=1,missed=1,state='uncovered')]

    def structure(self, line):
        """Use original instruction coordinates, including a filtered implicit constructor."""
        rows = []
        for method,number in (('<init>()V',2),('run()I',line)):
            identity = 'p/Model\t'+base64.b64encode(method.encode()).decode()
            rows += ['M\t'+identity+'\t1\t', 'I\t'+identity+f'\t0\t{number}\tAAAAAA==\t0']
        (self.engine/'method-structure.tsv').write_text('\n'.join(rows)+'\n')

    def classify(self, exclusions=()):
        """Read the same sidecar through its source-binding validator."""
        return verified_lines(classify(self.bundle,self.engine,self.evidence,exclusions),self.index)

    def test_complete_compiler_inventory_and_zero_counter(self):
        proof = self.classify()
        self.assertEqual(proof['main','Model.kt',2],'jacoco_zero_instruction_counter')
        self.assertEqual(proof['main','Model.kt',3],'compiler_proven_declaration')
        self.assertEqual(proof['main','Model.kt',5],'compiler_proven_structural_line')
        self.assertNotIn(('main','Model.kt',4),proof)

    def test_external_gzip_matches_plain_and_checks_logical_eof(self):
        """Fresh XML/raw uses exact external facts, with no local plaintext mirror."""
        import shutil
        from ioscoverage.analysis.android.structure_storage import compress
        expected = self.classify()
        external = self.engine/'external';external.mkdir()
        graph = external/'method-structure.tsv'
        shutil.move(self.engine/'method-structure.tsv',graph)
        compress(graph)
        actual = classify(self.bundle,self.engine,self.evidence,(),structure_path=graph)
        self.assertEqual(verified_lines(actual,self.index),expected)
        self.assertFalse((self.engine/'method-structure.tsv').exists())
        descriptor = graph.with_suffix('.tsv.storage.json')
        metadata = json.loads(descriptor.read_bytes());metadata['logical_sha256']='0'*64
        descriptor.write_text(json.dumps(metadata))
        with self.assertRaises(ValueError):classify(self.bundle,self.engine,self.evidence,(),structure_path=graph)

    def test_missing_line_table_and_excluded_class_cannot_authorize_gray(self):
        self.structure(-1)
        self.assertEqual(self.classify(),{})
        self.structure(4)
        (self.engine/'jacoco.xml').write_text('<report/>')
        self.assertEqual(self.classify(['p/Model']),{})

    def test_missing_original_measured_method_cannot_authorize_gray(self):
        path = self.engine/'method-structure.tsv'
        path.write_text('\n'.join(path.read_text().splitlines()[:2])+'\n')
        self.assertEqual(self.classify(),{})

    def test_wrong_source_sha_module_and_root_are_rejected(self):
        document = classify(self.bundle,self.engine,self.evidence,())
        for field,value in (('source_sha256','f'*64),('module_id',':other'),('source_root_id','child')):
            wrong = copy.deepcopy(document)
            wrong['files'][0][field] = value
            with self.assertRaises((ValueError,KeyError)):
                verified_lines(wrong,self.index)

    def test_java_prelexical_escapes_cannot_acquire_zero_counter_exclusions(self):
        source = b'package p;\nclass Model {\n int run() {\n return 1;\n }\n // \\u000a\n}\n'
        self.source.update(path='Model.java',sha256=hashlib.sha256(source).hexdigest())
        self.bundle['source-index.json'] = json.dumps(self.index).encode()
        self.bundle['source'] = source
        classes = json.loads(self.bundle['class-index.json'])
        classes['classes'][0]['source_path'] = 'Model.java'
        self.bundle['class-index.json'] = json.dumps(classes).encode()
        (self.engine/'class-metadata.tsv').write_text('p/Model\t'+base64.b64encode(b'Model.java').decode()+'\t\n')
        self.assertEqual(self.classify(),{})

    def test_legacy_sidecar_never_authorizes_new_compiled_gray(self):
        document = classify(self.bundle,self.engine,self.evidence,())
        document['policy'] = 'android-source-classification/1'
        with self.assertRaises(ValueError):
            verified_lines(document,self.index)
        self.assertEqual(verified_lines(document,self.index,allow_legacy=True),{})

    def test_malformed_sidecars_fail_locally_without_attribute_errors(self):
        document = classify(self.bundle,self.engine,self.evidence,())
        wrong_lines = copy.deepcopy(document)
        wrong_lines['files'][0]['lines'] = []
        duplicate = copy.deepcopy(document)
        duplicate['files'] += copy.deepcopy(duplicate['files'])
        boolean_schema = {**document,'schema_version':True}
        for wrong in ([],wrong_lines,duplicate,boolean_schema):
            with self.assertRaises(ValueError):
                verified_lines(wrong,self.index)

    def test_literals_defaults_initializers_and_mixed_statements_are_not_candidates(self):
        source = ('class Model(val value: Int = call()) {\n'
                  ' fun run(value: Int = call()) {\n'
                  ' fun run() = call()\n'
                  ' } ; call()\n'
                  'val value = """\n}\nimport data\n"""\n'
                  'import valid.Type; call();\n')
        self.assertEqual(compiler_candidates('Model.kt',source),{})
        self.assertEqual(non_executable_lines('Model.kt',source),{})

    def test_current_source_and_binding_required_measured_partial_always_wins(self):
        projector = MergeRequestPresentation(None,None,None)
        binding = dict(source_root_id='main',module_id=':app')
        entry = dict(android={},path='Model.kt',mapping={3:3},source_bindings={'Model.kt':binding},
                     current_bindings={'Model.kt':binding},current_build=True,exact_source=True,
                     compiled_exclusions={('Model.kt',3):'compiler_proven_declaration'})
        self.assertEqual(projector._line_evidence(3,entry)['state'],'not_measurable')
        for field,value in (('current_build',False),('exact_source',False),
                            ('source_bindings',{'Model.kt':dict(source_root_id='child',module_id=':app')})):
            self.assertEqual(projector._line_evidence(3,{**entry,field:value})['state'],'unknown')
        entry['android']['Model.kt',3] = dict(covered=1,missed=1,state='uncovered')
        self.assertEqual(projector._line_evidence(3,entry),
                         dict(state='uncovered',measured=True,current_measured=True,partial_hit=True))
