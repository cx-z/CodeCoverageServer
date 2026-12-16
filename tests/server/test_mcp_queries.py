"""Cross-tool HTTP acceptance against fixed Git, real SQLite and shared MR presentation."""
import copy
import json
import unittest
from dataclasses import replace
from tests.server import test_mr_line_marks as fixture
from tests.server import test_mcp_transport as protocol


class MCPQueryTests(unittest.TestCase):
    """Tests the public MCP boundary rather than calling tool implementation methods."""
    rpc=protocol.MCPTransportTests.rpc
    init=protocol.MCPTransportTests.init

    def setUp(self):
        """Reuses the established real-Git mark fixture without inheriting unrelated tests."""
        self.f=fixture.MRLineMarksHTTPTests()
        self.f.setUp(); self.addCleanup(self.f.doCleanups)
        self.server=self.f.server
        self.store=self.server.config.mcp_token_store
        user=self.server.config.account_store.resolve_session(self.f.cookie.split('=',1)[1])
        self.user=user
        self.token=self.store.create(user['id'],'AI',['mcp_read','mcp_line_mark'])['token']
        self.session=self.init(self.token)

    def call(self,name,args=None,token=None,session=None):
        """Calls a discovered tool over JSON-RPC and checks the common envelope."""
        status,_,wire=self.rpc(dict(jsonrpc='2.0',id=10,method='tools/call',params=dict(name=name,arguments=args or {})),
                              token=token or self.token,session=session or self.session)
        self.assertEqual(status,200,wire); self.assertIn('result',wire,wire)
        result=wire['result']['structuredContent']
        self.assertEqual(result['schema_version'],1)
        self.assertEqual(wire['result']['isError'],bool(result['error']['code']))
        return result

    def test_all_read_tools_and_bound_pagination(self):
        f=self.f; cid=f.cycle_id
        cap=self.call('get_capabilities')['data']
        self.assertEqual(cap['platforms']['android']['coverage_engine'],'jacoco')
        listed=self.call('list_cycles',{'project':'ExampleApp','mr_iid':'42','limit':1})
        self.assertEqual(listed['data']['cycles'][0]['id'],cid)
        resolved=self.call('resolve_mr',{'mr_url':f.gitlab.merge_request.web_url})
        self.assertEqual(resolved['data']['cycle']['id'],cid,resolved)
        summary=self.call('get_coverage_summary',{'cycle_id':cid})['data']
        self.assertEqual(summary['projection']['summary'],f.view()['projection']['summary'])
        self.assertEqual(summary['formal_report']['source'],'formal_report')
        files=self.call('list_coverage_files',{'cycle_id':cid})['data']
        self.assertEqual(files['files'][0]['partially_covered'],1)
        identity=dict(cycle_id=cid,page_version=files['page_version'],presentation_id=files['presentation_id'],file_id=f.file_id)
        first=self.call('get_file_coverage',{**identity,'limit':2})['data']
        self.assertEqual(len(first['lines']),2)
        self.assertEqual(first['file']['partially_covered'],files['files'][0]['partially_covered'])
        second=self.call('get_file_coverage',{**identity,'limit':2,'cursor':first['next_cursor']})['data']
        self.assertEqual(second['lines'][0]['new_line_number'],3)
        wrong=self.call('get_file_coverage',{**identity,'state':'uncovered','cursor':first['next_cursor']})
        self.assertEqual(wrong['error']['code'],'invalid_fields')
        partial=self.call('get_file_coverage',{**identity,'state':'partially_covered'})['data']['lines']
        self.assertEqual(len(partial),1)
        self.assertEqual(partial[0]['state'],'uncovered')
        self.assertTrue(self.call('get_analysis_status',{'cycle_id':cid})['data']['retained_success'])
        inventory=self.call('get_build_run_status',{'cycle_id':cid})['data']
        self.assertEqual(inventory['items'],[]) # fixture evidence is intentionally independent of receipts
        self.assertNotIn(str(f.runtime.root),json.dumps(summary))
        self.assertNotIn('output_directory',json.dumps(summary))

    def test_visibility_before_source_or_upstream_lookup(self):
        f=self.f
        outsider=self.server.config.account_store.resolve_session(f.outsider.split('=',1)[1])
        token=self.store.create(outsider['id'],'outsider',['mcp_read'])['token']; session=self.init(token)
        original=f.gitlab.fetch
        f.gitlab.fetch=lambda *a,**k: self.fail('upstream must not run before ownership')
        try:
            for name in ('get_coverage_summary','list_coverage_files','get_analysis_status','get_build_run_status'):
                result=self.call(name,{'cycle_id':f.cycle_id},token,session)
                self.assertEqual(result['error']['code'],'cycle_not_found',name)
            result=self.call('resolve_mr',{'mr_url':f.gitlab.merge_request.web_url},token,session)
            self.assertEqual(result['error']['code'],'cycle_not_found')
        finally: f.gitlab.fetch=original

    def test_diff_only_expiry_source_and_old_success_failure(self):
        f=self.f
        state=self.server.config.analysis_state_store
        state.request_analysis(f.cycle_id,'manual_retry'); generation=state.claim(f.cycle_id)
        state.complete_failure(f.cycle_id,generation,'llvm_export','tool_failed','private /sensitive/path')
        summary=self.call('get_coverage_summary',{'cycle_id':f.cycle_id})['data']
        self.assertEqual(summary['analysis']['status'],'failed')
        self.assertTrue(summary['analysis']['retained_success'])
        self.assertNotIn('/sensitive',json.dumps(summary))
        old=self.call('list_coverage_files',{'cycle_id':f.cycle_id})['data']
        f.show('121',f.git.commit({f.path:f.git.original+'another_call()\n'}))
        expired=self.call('list_coverage_files',{'cycle_id':f.cycle_id,'presentation_id':old['presentation_id']})
        self.assertEqual(expired['error']['code'],'presentation_expired')
        # No successful publication: the domain issues source-only data with no percentage.
        import sqlite3
        with sqlite3.connect(f.runtime.database) as db:
            db.execute('DELETE FROM cycle_analysis_states WHERE cycle_id=?',(f.cycle_id,))
        summary=self.call('get_coverage_summary',{'cycle_id':f.cycle_id})['data']
        self.assertEqual(summary['status'],'diff_only')
        self.assertIsNone(summary['formal_report'])
        self.assertIsNone(summary['projection']['summary']['changed_line_coverage_percent'])
        self.assertEqual(summary['analysis']['display_status'],'waiting_build')
        files=self.call('list_coverage_files',{'cycle_id':f.cycle_id})['data']
        detail=self.call('get_file_coverage',dict(cycle_id=f.cycle_id,page_version=files['page_version'],
                         presentation_id=files['presentation_id'],file_id=files['files'][0]['file_id']))['data']
        self.assertTrue(all(not row.get('can_mark_unreachable') for row in detail['lines']))

    def test_cycle_filters_and_cursor_scope(self):
        """Exercises SQL keyset continuation and rejects cross-query/account reuse."""
        f=self.f
        for iid in ('43','44','45'):
            self.server.config.coverage_store.create_or_get_cycle_for_user(dict(schema_version=1,project='ExampleApp',
                mr_iid=iid,target_branch='main',base_sha=f.git.base,head_sha=f.git.a),self.user['id'])
        first=self.call('list_cycles',{'limit':2})['data']
        second=self.call('list_cycles',{'limit':2,'cursor':first['next_cursor']})['data']
        self.assertEqual(len({c['id'] for c in first['cycles']+second['cycles']}),4)
        self.assertIsNone(second['next_cursor'])
        self.assertEqual(self.call('list_cycles',{'project':'missing','cursor':first['next_cursor']})['error']['code'],'invalid_fields')
        self.assertEqual(self.call('list_cycles',{'updated_after':'yesterday'})['error']['code'],'invalid_fields')
        self.assertEqual(self.call('list_cycles',{'updated_after':'2999-01-01T00:00:00+00:00'})['data']['cycles'],[])

    def test_inventory_pending_ready_and_live_wait_states(self):
        """Uses ordinary storage registration/upload paths and preserves pending receipts."""
        import io,uuid
        from tests.server import test_automatic_analysis as uploads
        from unittest.mock import patch
        f=self.f; store=self.server.config.coverage_store
        from ioscoverage.storage.builds import BuildStoreMixin
        from types import MethodType
        store.get_build=MethodType(BuildStoreMixin.get_build,store)
        store.artifact_validator=uploads.FakeArtifactValidator()
        build_id=str(uuid.uuid4())
        manifest,artifacts=uploads.build_fixture(f.cycle_id,build_id)
        manifest.update(git_sha=f.git.a,target_sha_at_build=f.git.base,merge_base_sha=f.git.base)
        with patch.object(store,'_validate_build_git_snapshot'):
            store.register_build(manifest,{key:(value[0],io.BytesIO(value[1])) for key,value in artifacts.items()},1024*1024)
        inventory=self.call('get_build_run_status',{'cycle_id':f.cycle_id})['data']['items']
        self.assertEqual(inventory[0]['reason'],'waiting_runs')
        metadata=uploads.run_metadata(f.cycle_id,build_id)
        import hashlib
        store.save_run(metadata,hashlib.sha256(b'profile').hexdigest(),metadata['run_id']+'.profraw',io.BytesIO(b'profile'),1024)
        pending=uploads.run_metadata(f.cycle_id,str(uuid.uuid4()))
        store.save_run(pending,hashlib.sha256(b'pending-profile').hexdigest(),pending['run_id']+'.profraw',io.BytesIO(b'pending-profile'),1024)
        first=self.call('get_build_run_status',{'cycle_id':f.cycle_id,'limit':1})['data']
        collected=first['items']; cursor=first['next_cursor']
        while cursor:
            next_page=self.call('get_build_run_status',{'cycle_id':f.cycle_id,'limit':1,'cursor':cursor})['data']
            collected+=next_page['items']; cursor=next_page['next_cursor']
        self.assertEqual(len(collected),3)
        self.assertIn('waiting_build',[r['reason'] for r in collected])
        self.assertTrue(any(r['analyzable'] for r in collected))
        self.assertNotIn('device_id',json.dumps(collected))
        self.assertNotIn('artifacts',json.dumps(collected))

    def test_long_source_and_evidence_are_bounded_without_losing_line_continuation(self):
        """Large row payloads keep explicit truncation and total/next_cursor semantics."""
        from ioscoverage.server.mcp.projections import line
        raw=dict(new_line_number=1,state='uncovered',coverage_source='none',source_text='界'*10000,
                 regions=[dict(count=0,covered=False)]*500,can_mark_unreachable=True)
        bounded=line(raw)
        self.assertLessEqual(len(bounded['source_text'].encode()),4096)
        self.assertEqual(bounded['source_status'],'truncated')
        self.assertTrue(bounded['evidence_truncated']); self.assertEqual(bounded['region_count'],500)
        self.assertLessEqual(len(bounded['regions']),16)

    def test_admin_visibility_and_mr_failure_states_without_mutation(self):
        """Admin scope stays user-scoped; lookups never create Cycles or retry analysis."""
        from ioscoverage.integrations.gitlab_mr import GitLabMRClientError
        f=self.f
        admin=self.server.config.account_store.create_user('query-admin','password-value','admin')
        token=self.store.create(admin['id'],'Admin',['mcp_read'])['token']; session=self.init(token)
        self.assertEqual(self.call('list_cycles',{},token,session)['data']['visibility'],'all')
        self.assertEqual(self.call('get_coverage_summary',{'cycle_id':f.cycle_id},token,session)['error']['code'],'')
        before=self.server.config.analysis_state_store.get_state(f.cycle_id)
        count=len(self.server.config.coverage_store.list_cycles())
        original=f.gitlab.fetch
        try:
            for status in ('mr_not_found','mr_not_open','mr_diff_refs_not_ready'):
                def fail(*args,**kwargs): raise GitLabMRClientError(status,'safe',409)
                f.gitlab.fetch=fail
                result=self.call('resolve_mr',{'mr_url':f.gitlab.merge_request.web_url})
                self.assertEqual(result['data']['status'],status)
            f.gitlab.fetch=lambda *args,**kwargs: (_ for _ in ()).throw(GitLabMRClientError('gitlab_timeout','private',504))
            self.assertEqual(self.call('resolve_mr',{'mr_url':f.gitlab.merge_request.web_url})['error']['code'],'upstream_unavailable')
            unregistered=self.call('resolve_mr',{'mr_url':'https://git.example.com/other/project/merge_requests/1'})
            self.assertEqual(unregistered['error']['code'],'project_not_registered')
        finally: f.gitlab.fetch=original
        self.assertEqual(len(self.server.config.coverage_store.list_cycles()),count)
        self.assertEqual(self.server.config.analysis_state_store.get_state(f.cycle_id),before)

    def test_review_large_file_pages_never_copy_unselected_row_evidence(self):
        """A warm 10k-row view projects only the requested page, including continuation."""
        from unittest.mock import patch
        from ioscoverage.server.mcp import projections
        class NoDeepcopy(dict):
            def __deepcopy__(self,memo):
                raise AssertionError('unselected rows must remain in the immutable snapshot')
        f=self.f; files=self.call('list_coverage_files',{'cycle_id':f.cycle_id})['data']
        identity=dict(cycle_id=f.cycle_id,page_version=files['page_version'],presentation_id=files['presentation_id'],file_id=f.file_id)
        _,snapshot=f.resolver._presentation_snapshot(files['presentation_id'],derived=True)
        detail=snapshot['details'][f.file_id]
        original=detail['lines']
        detail['lines']=[NoDeepcopy(new_line_number=n,source_text='call()',state='uncovered',coverage_source='none',regions=[])
                         for n in range(1,10001)]
        detail['lines'][100]['partially_covered']=True
        try:
            with patch.object(projections,'line',wraps=projections.line) as project:
                first=self.call('get_file_coverage',{**identity,'limit':1})['data']
                self.assertEqual(first['total'],10000); self.assertEqual(len(first['lines']),1)
                self.assertEqual(project.call_count,1)
                second=self.call('get_file_coverage',{**identity,'limit':1,'cursor':first['next_cursor']})['data']
                self.assertEqual(second['lines'][0]['new_line_number'],2)
                self.assertEqual(project.call_count,2)
                partial=self.call('get_file_coverage',{**identity,'state':'partially_covered','limit':1})['data']
                self.assertEqual(partial['total'],1); self.assertEqual(partial['lines'][0]['new_line_number'],101)
                self.assertEqual(partial['file']['partially_covered'],1)
                self.assertEqual(project.call_count,3)
        finally:
            detail['lines']=original
