"""Completion-bound fallback ownership and the real extension file consumer."""

import copy
import hashlib
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ioscoverage.storage.reports import CoverageReportError
from tests.server import test_android_mr_presentation as harness
from tests.web.test_report_ui import ReportFixture


class AndroidFormalFallbackTests(unittest.TestCase):
    def setUp(self):
        """Publish a small formal fixture; only independent evidence reads are substituted."""
        self.h = harness.AndroidStrictPresentationTests()
        self.h.setUp()
        self.addCleanup(self.h.doCleanups)
        self.current = self.h.evidence
        self.disk = ReportFixture(self.h.f.cycle,self.current['build_id'])
        self.addCleanup(self.disk.close)
        self.directory = self.disk.cycle_directory
        formal = self.h.formal
        summary = dict(status='complete',coverage_engine='jacoco',cycle_id=self.disk.cycle_id,
            current_build_id=self.disk.build_id,cycle_input_set_sha256=self.disk.cycle_sha,
            changed_line_coverage_percent=formal['summary']['changed_line_coverage_percent'],
            lines=dict(**formal['summary'],deleted_excluded=0,covered_with_inherited_evidence=0),
            per_file=[dict(**f,git_status='A',deleted_excluded=0) for f in formal['files']])
        changed = [dict(**line,repo_relative_path=detail['file']['repo_relative_path'],
            coverage_engine='jacoco',instruction_evidence=self.current['payload']['lines'].get(
                (detail['file']['repo_relative_path'],line['new_line_number']),{}))
            for detail in formal['details'].values() for line in detail['lines']]
        self.index = dict(roots=[dict(source_root_id='main',kind='main')],
            files=[dict(path='Model.java',source_root_id='main',module_id=':app')])
        for name,value in [('summary.json',summary),('cumulative-line-coverage.json',dict(lines=changed)),
                ('source-index.json',self.index),('line-evidence.json',dict(lines=[dict(path=path,**line)
                    for (path,_),line in self.current['payload']['lines'].items()]))]:
            self.disk._write_json(self.directory/name,value)
        self.disk.refresh_cycle_reference()
        self.h.report = self.disk.store.get_report(self.disk.cycle_id)
        self.entries = []
        self.h.resolver.report_store = SimpleNamespace(get_report=self.disk.store.get_report,
            get_mr_report_snapshot=self.disk.store.get_mr_report_snapshot,
            get_mr_evidence_references=lambda *args:[],get_mr_evidence=lambda *args,**kwargs:copy.deepcopy(self.entries))

    def resolve_file(self, version='123'):
        """Use the production resolver, projector, storage validator and extension contract."""
        result = self.h.resolver.resolve_presentation(self.h.url,version)
        file = next(f for f in result['projection']['files'] if f['repo_relative_path']=='Model.java')
        detail = self.h.resolver.resolve_presentation(self.h.url,version,result['presentation_id'],file['file_id'])
        contracts = Path(__file__).resolve().parents[3]/'chrome_plugins/GitLabCoverageExtension/src/shared/contracts.js'
        subprocess.run(['node','-e',"const c=require(process.argv[1]);let s='';process.stdin.on('data',x=>s+=x);process.stdin.on('end',()=>c.validatePresentationFile(JSON.parse(s)));",str(contracts)],
            input=json.dumps(detail),text=True,capture_output=True,check=True)
        return {line['new_line_number']:line for line in detail['lines']}

    def test_formal_fallback_has_completion_bound_sha_identity(self):
        """An unreadable independent completion still gives consumable formal green and partial red."""
        self.entries = [dict(build_id=self.current['build_id'],payload=None,error='evidence_unavailable')]
        with patch.object(self.disk.store,'_load_latest',wraps=self.disk.store._load_latest) as read:
            snapshot = self.disk.store.get_mr_report_snapshot(self.disk.cycle_id,self.h.report)
            self.assertEqual(read.call_count,1)
        expected = dict(input_set_sha256=self.disk.cycle_sha,
            export_sha256=hashlib.sha256((self.directory/'line-evidence.json').read_bytes()).hexdigest())
        self.assertEqual(snapshot['evidence_identity'],expected)
        rows = self.resolve_file()
        self.assertEqual((rows[2]['state'],rows[3]['state']),('covered','uncovered'))
        self.assertEqual(rows[2]['evidence'],dict(build_id=self.current['build_id'],
            git_sha=self.h.diff['head_sha'],**expected))

    def test_unavailable_current_independent_does_not_relax_root_or_module(self):
        """Valid historical full hits win; wrong module/root candidates never turn partial green."""
        old = self.h.fixture.evidence()
        self.h.f.builds[old['build_id']]['git_sha'] = self.h.diff['head_sha']
        original = copy.deepcopy(self.current['payload'])
        original['lines']['Model.java',3].update(covered=2,missed=0,state='covered')
        version = 200
        for current_state in ('readable','missing','unreadable'):
            for field,value in ((None,None),('module_id',':other'),('source_root_id','other')):
                with self.subTest(current_state=current_state,field=field):
                    old['payload'] = copy.deepcopy(original)
                    if field:
                        old['payload']['source_bindings']['Model.java'][field] = value
                        if field == 'source_root_id':
                            for line in old['payload']['lines'].values():
                                line['source_root_id'] = value
                    self.entries = [old]
                    if current_state == 'readable':
                        self.entries.append(self.current)
                    elif current_state == 'unreadable':
                        self.entries.append(dict(build_id=self.current['build_id'],payload=None))
                    rows = self.resolve_file(str(version))
                    version += 1
                    self.assertEqual(rows[3]['state'],'uncovered' if field else 'covered')

    def test_formal_source_index_is_completion_protected_and_unambiguous(self):
        """Never accept a changed or path-ambiguous ownership manifest."""
        self.index['files'][0]['module_id'] = ':other'
        self.disk._write_json(self.directory/'source-index.json',self.index)
        with self.assertRaises(CoverageReportError):
            self.disk.store.get_mr_report_snapshot(self.disk.cycle_id,self.h.report)
        self.index['files'].append(copy.deepcopy(self.index['files'][0]))
        self.disk._write_json(self.directory/'source-index.json',self.index)
        self.disk.refresh_cycle_reference()
        with self.assertRaises(CoverageReportError):
            self.disk.store.get_mr_report_snapshot(self.disk.cycle_id,self.h.report)

    def test_formal_absent_binding_does_not_authorize_an_arbitrary_historical_file(self):
        """An authoritative current index must include the candidate's path."""
        old = self.h.fixture.evidence()
        self.h.f.builds[old['build_id']]['git_sha'] = self.h.diff['head_sha']
        old['payload'] = copy.deepcopy(self.current['payload'])
        old['payload']['lines']['Model.java',3].update(covered=2,missed=0,state='covered')
        self.entries = [old]
        self.index['files'] = []
        self.disk._write_json(self.directory/'source-index.json',self.index)
        self.disk.refresh_cycle_reference()
        self.assertEqual(self.resolve_file()[3]['state'],'uncovered')
