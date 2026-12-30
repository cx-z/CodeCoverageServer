"""Exact Android compiler source proof preserves CRLF and old compact anchors."""
import unittest
from types import SimpleNamespace
from ioscoverage.analysis.mr_presentation import MergeRequestPresentation
from ioscoverage.storage.mr_line_state import source_digest


class AndroidMRSourceIdentityTests(unittest.TestCase):
    path='A.java';head='a'*40;base='b'*40
    source='class A {\n  int run(){return 1;}\n}\n'

    def project(self, newline, mode, changed=False):
        original=self.source.replace('\n',newline)
        current=original.replace('return 1','return 2') if changed else original
        build_sha='c'*40 if changed else self.head
        def raw(sha,path):return (current if sha==self.head else original).encode()
        repository=SimpleNamespace(validate_build_snapshot=lambda *args:None,source_bytes=raw,
            source=lambda sha,path:raw(sha,path).decode().replace('\r\n','\n').replace('\r','\n'))
        build=dict(id='build',cycle_id='cycle',artifact_state='ready',git_sha=build_sha,manifest_sha256='d'*64,
            manifest=dict(variant='debug',application_id='fixture',process_scope='main',scope_policy='all-packaged-v1',jacoco_version='0.8.16'))
        binding={self.path:dict(source_root_id='main',module_id=':app')}
        published=dict(build_id='build',source_bindings=binding,details={})
        proof={(self.path,1):'compiler_proven_declaration'}
        evidence=[]
        if mode=='formal':published['compiled_exclusions']=proof
        else:
            evidence=[dict(build_id='build',input_set_sha256='e'*64,export_sha256='f'*64,
                inputs=dict(cycle_id='cycle',build_id='build',manifest_sha256='d'*64),
                payload=dict(coverage_engine='jacoco',lines={},source_bindings=binding,compiled_exclusions=proof))]
        projector=MergeRequestPresentation(repository,SimpleNamespace(platform='android'),SimpleNamespace(get_build=lambda *args:build))
        change=SimpleNamespace(new_path=self.path,binary=False,changed_new_lines=[1])
        projector._diff=lambda old,new:[change] if old==self.base else []
        result=projector.project('cycle',dict(head_sha=self.head,start_sha=self.base,base_sha=self.base),evidence,published)
        return next(iter(result['details'].values()))['lines'][0]

    def test_raw_and_formal_compiler_proof_use_exact_same_lf_or_crlf_blob(self):
        for newline in ('\n','\r\n'):
            for mode in ('raw','formal'):
                with self.subTest(newline=repr(newline),mode=mode):
                    self.assertEqual(self.project(newline,mode)['state'],'not_measurable')
                    self.assertNotEqual(self.project(newline,mode,changed=True)['state'],'not_measurable')

    def test_existing_text_mode_compact_anchor_keeps_crlf_measurement(self):
        source=self.source.replace('\n','\r\n')
        state=SimpleNamespace(load=lambda:{(self.head,self.path,source_digest(self.source),'','main',':app'):[(1,'covered')]},retryable=False)
        repo=SimpleNamespace(validate_build_snapshot=lambda *args:None,source_bytes=lambda *args:source.encode(),source=lambda *args:self.source)
        projector=MergeRequestPresentation(repo,SimpleNamespace(platform='android'),None,state)
        change=SimpleNamespace(new_path=self.path,binary=False,changed_new_lines=[1])
        projector._diff=lambda old,new:[change] if old==self.base else []
        result=projector.project('cycle',dict(head_sha=self.head,start_sha=self.base,base_sha=self.base),[])
        self.assertEqual(next(iter(result['details'].values()))['lines'][0]['state'],'covered')
