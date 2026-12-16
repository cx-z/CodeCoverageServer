"""Android MCP semantics over real fixed Java source, shared SQLite and HTTP."""
import copy
import logging
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from ioscoverage.integrations.gitlab_mr import GitLabMergeRequest
from ioscoverage.runtime import RuntimePaths
from ioscoverage.server.bootstrap import create_server
from tests.server import test_android_mr_presentation as android
from tests.server import test_mcp_queries as queries


class AndroidMCPTests(unittest.TestCase):
    rpc=queries.MCPQueryTests.rpc
    init=queries.MCPQueryTests.init
    call=queries.MCPQueryTests.call

    def setUp(self):
        """Starts the same service with a trusted Android registry and independently verified facts."""
        a=self.a=android.AndroidStrictPresentationTests(); a.setUp(); self.addCleanup(a.doCleanups)
        self.temporary=tempfile.TemporaryDirectory(); self.addCleanup(self.temporary.cleanup)
        runtime=RuntimePaths.from_root(Path(self.temporary.name))
        registry=a.resolver.gitlab_client.project_registry
        mr=GitLabMergeRequest(project='ExampleApp',project_display_name='Example App',iid=18,
            web_url=a.url,state='opened',source_branch='feature',target_branch='main',**a.diff)
        gitlab=SimpleNamespace(project_registry=registry,fetch=lambda *args,**kwargs:mr,
            fetch_latest_version=lambda url:dict(id='123',diff=a.diff),fetch_version_refs=lambda url,version:a.diff)
        self.server=create_server('127.0.0.1',0,'operator-test-value',runtime,registry,
            gitlab_mr_client=gitlab,start_analysis_scheduler=False,enable_repository_sync=False,
            logger=logging.getLogger('android-mcp'))
        thread=threading.Thread(target=self.server.serve_forever,daemon=True); thread.start()
        def stop():
            self.server.shutdown(); self.server.server_close(); thread.join(2)
        self.addCleanup(stop)
        self.user=self.server.config.account_store.create_user('android-reader','password-value','developer')
        cycle,_,_=self.server.config.coverage_store.create_or_get_cycle_for_user(dict(schema_version=1,
            project='ExampleApp',mr_iid='18',mr_url=a.url,target_branch='main',base_sha=a.diff['base_sha'],
            head_sha=a.diff['head_sha']),self.user['id'])
        self.cid=cycle['id']; a.f.cycle=self.cid
        for build in a.f.builds.values(): build['cycle_id']=self.cid
        a.evidence['inputs']['cycle_id']=self.cid
        # Row 2 has measured misses, row 3 is partially covered. They must remain distinct red subsets.
        a.evidence['payload']['lines'][('Model.java',2)].update(covered=0,missed=2,state='uncovered')
        a.formal=a.f.projector.project(self.cid,a.diff,[a.evidence],dict(build_id=a.evidence['build_id'],details={}))
        a.report.update(cycle_id=self.cid,summary=copy.deepcopy(a.formal['summary']),generation=1,
                        platform='android',variant='debug',line_policy='all_measurable_instructions')
        state=self.server.config.analysis_state_store
        state.request_analysis(self.cid,'manual_retry'); state.claim(self.cid)
        state.complete_success(self.cid,1,dict(orchestration_input_sha256='a'*64,cycle_input_set_sha256='b'*64,
            current_build_id=a.evidence['build_id'],output_directory=str(a.f.root),summary=a.report['summary']))
        resolver=self.server.config.merge_request_coverage_resolver
        resolver.coverage_store.get_build=lambda key:copy.deepcopy(a.f.builds[key])
        resolver.report_store=a.resolver.report_store
        resolver.report_store.discover_mr_evidence_references=lambda cycle,report:[]
        resolver.report_store.get_mr_evidence_references=lambda cycle,report,**kwargs:[]
        self.token=self.server.config.mcp_token_store.create(self.user['id'],'Android AI',['mcp_read','mcp_line_mark'])['token']
        self.session=self.init(self.token)

    def test_android_shared_query_semantics(self):
        """Preserves instruction partial red and engine-specific formal/MR labels."""
        summary=self.call('get_coverage_summary',{'cycle_id':self.cid})
        self.assertEqual(summary['error']['code'],'',summary)
        self.assertEqual(summary['data']['coverage_engine'],'jacoco')
        self.assertEqual(summary['data']['platform'],'android')
        files=self.call('list_coverage_files',{'cycle_id':self.cid})['data']
        java=next(f for f in files['files'] if f['repo_relative_path']=='Model.java')
        self.assertEqual(java['partially_covered'],1)
        data=self.call('get_file_coverage',dict(cycle_id=self.cid,page_version=files['page_version'],
            presentation_id=files['presentation_id'],file_id=java['file_id']))
        self.assertEqual(data['error']['code'],'',data)
        self.assertEqual(data['data']['file']['partially_covered'],java['partially_covered'])
        rows={r['new_line_number']:r for r in data['data']['lines']}
        self.assertEqual(rows[3]['state'],'uncovered'); self.assertTrue(rows[3]['partially_covered'])
        self.assertFalse(rows[3].get('can_mark_unreachable'))
        self.assertTrue(rows[2]['can_mark_unreachable'])
        self.assertTrue(all(r['regions']==[] for r in rows.values()))

    def test_completion_verified_android_formal_report_through_mcp(self):
        """The MCP page consumes real hashed Android report/source/instruction files."""
        import hashlib
        from tests.web.test_report_ui import ReportFixture
        disk=ReportFixture(self.cid,self.a.evidence['build_id'],analysis_root=self.server.config.data_dir.parent/'analysis')
        self.addCleanup(disk.close)
        formal=self.a.formal
        summary=dict(status='complete',coverage_engine='jacoco',cycle_id=self.cid,current_build_id=disk.build_id,
            cycle_input_set_sha256=disk.cycle_sha,variant='debug',
            changed_line_coverage_percent=formal['summary']['changed_line_coverage_percent'],
            lines=dict(**formal['summary'],deleted_excluded=0,covered_with_inherited_evidence=0),
            per_file=[dict(**file,git_status='A',deleted_excluded=0) for file in formal['files']])
        changed=[dict(**row,repo_relative_path=detail['file']['repo_relative_path'],coverage_engine='jacoco',
                      instruction_evidence=self.a.evidence['payload']['lines'].get((detail['file']['repo_relative_path'],row['new_line_number']),{}))
                 for detail in formal['details'].values() for row in detail['lines']]
        index=dict(roots=[dict(source_root_id='main',kind='main')],
                   files=[dict(path='Model.java',source_root_id='main',module_id=':app')])
        for name,value in [('summary.json',summary),('cumulative-line-coverage.json',dict(lines=changed)),
                           ('source-index.json',index),('line-evidence.json',dict(lines=[dict(path=path,**row)
                            for (path,_),row in self.a.evidence['payload']['lines'].items()]))]:
            disk._write_json(disk.cycle_directory/name,value)
        disk.refresh_cycle_reference()
        resolver=self.server.config.merge_request_coverage_resolver
        resolver.report_store=disk.store
        before=self.call('get_coverage_summary',{'cycle_id':self.cid})
        self.assertEqual(before['error']['code'],'',before)
        self.assertEqual(before['data']['platform'],'android')
        files=self.call('list_coverage_files',{'cycle_id':self.cid})['data']
        java=next(file for file in files['files'] if file['repo_relative_path']=='Model.java')
        identity=dict(cycle_id=self.cid,page_version=files['page_version'],presentation_id=files['presentation_id'],file_id=java['file_id'])
        first=self.call('get_file_coverage',{**identity,'limit':1})['data']
        self.assertEqual(first['file']['partially_covered'],java['partially_covered'])
        pages=first['lines']; cursor=first['next_cursor']
        while cursor:
            page=self.call('get_file_coverage',{**identity,'limit':1,'cursor':cursor})['data']
            pages.extend(page['lines']); cursor=page['next_cursor']
        self.assertTrue(any(row.get('partially_covered') for row in pages))
        partial=self.call('get_file_coverage',{**identity,'state':'partially_covered'})['data']
        self.assertEqual(partial['total'],1)
        self.assertEqual(partial['file']['partially_covered'],1)
        self.assertEqual(partial['lines'][0]['state'],'uncovered')
        # Cold report verification rejects changed bytes without altering the published marker.
        from ioscoverage.storage.reports import CoverageReportError
        output=disk.cycle_directory/'line-evidence.json'
        completion=(disk.cycle_directory/'complete.json').read_bytes()
        original=output.read_bytes(); output.write_bytes(original+b' ')
        try:
            with self.assertRaises(CoverageReportError): disk.store.get_report(self.cid)
        finally: output.write_bytes(original)
        self.assertEqual((disk.cycle_directory/'complete.json').read_bytes(),completion)
