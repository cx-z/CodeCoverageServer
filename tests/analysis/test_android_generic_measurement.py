"""Generic file roles cannot hide verified Android instruction/compact facts."""
import unittest
from types import SimpleNamespace
from ioscoverage.analysis.mr_presentation import MergeRequestPresentation
from ioscoverage.storage.mr_line_state import source_digest


class AndroidGenericMeasurementTests(unittest.TestCase):
    path='proof.text';source='run();\n';head='a'*40;base='b'*40

    def projector(self,line_state=None):
        change=SimpleNamespace(new_path=self.path,binary=False,changed_new_lines=[1])
        repository=SimpleNamespace(validate_build_snapshot=lambda *args:None,
            source=lambda *args:self.source,source_bytes=lambda *args:self.source.encode())
        build=dict(id='build',cycle_id='cycle',artifact_state='ready',git_sha=self.head,manifest_sha256='c'*64)
        projector=MergeRequestPresentation(repository,SimpleNamespace(platform='android'),
            SimpleNamespace(get_build=lambda key:build),line_state)
        projector._diff=lambda old,new:[change] if old==self.base else []
        return projector

    def test_compact_complete_partial_and_zero_measurement_veto_generic_gray(self):
        for fact,expected in (('covered','covered'),('partial','uncovered'),('measured','uncovered')):
            with self.subTest(fact=fact):
                state=SimpleNamespace(load=lambda:{(self.head,self.path,source_digest(self.source),'','main',':app'):[(1,fact)]},retryable=False)
                result=self.projector(state).project('cycle',dict(head_sha=self.head,start_sha=self.base,base_sha=self.base),[])
                row=next(iter(result['details'].values()))['lines'][0]
                self.assertEqual(row['state'],expected)
                self.assertNotEqual(row.get('reason'),'non_instrumented_file_type')

    def test_raw_coordinates_and_raw_counters_include_generic_rule_files(self):
        diff=dict(head_sha=self.head,start_sha=self.base,base_sha=self.base)
        projector=self.projector()
        self.assertEqual(projector.android_raw_coordinates('cycle',diff,['build']),{'build':frozenset({(self.path,1)})})
        for hit,miss,expected in ((1,0,'covered'),(1,1,'uncovered'),(0,1,'uncovered')):
            with self.subTest(hit=hit,miss=miss):
                item=dict(build_id='build',input_set_sha256='d'*64,export_sha256='e'*64,
                    inputs=dict(cycle_id='cycle',build_id='build',manifest_sha256='c'*64),
                    payload=dict(coverage_engine='jacoco',lines={(self.path,1):dict(source_root_id='main',
                        path=self.path,line=1,state=expected,covered=hit,missed=miss)}))
                result=self.projector().project('cycle',diff,[item])
                self.assertEqual(next(iter(result['details'].values()))['lines'][0]['state'],expected)

    def test_generic_file_without_measurement_stays_gray(self):
        result=self.projector().project('cycle',dict(head_sha=self.head,start_sha=self.base,base_sha=self.base),[])
        row=next(iter(result['details'].values()))['lines'][0]
        self.assertEqual((row['state'],row['proof_kind']),('not_measurable','file_rule'))
