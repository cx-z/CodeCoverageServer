"""MCP row writes share Web evidence, idempotency and version/concurrency boundaries."""
import copy
import json
import sqlite3
import unittest
from concurrent.futures import ThreadPoolExecutor
from tests.server import test_mcp_queries as queries
from tests.server import test_mcp_android as android


class MCPMarkTests(queries.MCPQueryTests):
    """Extends the query gate with actual mark and revoke HTTP operations."""

    def payload(self,view=None,line=1,annotation=None):
        """Builds only the opaque identity the server has issued to the client."""
        return dict(cycle_id=self.f.cycle_id,**self.f.action(view or self.f.view(),line=line,annotation=annotation))

    def test_mark_replay_revoke_and_web_interleaving(self):
        f=self.f; original=copy.deepcopy(f.strict); view=f.view(); payload=self.payload(view)
        marked=self.call('set_line_unreachable',payload)
        self.assertEqual(marked['error']['code'],'',marked)
        annotation=marked['data']['annotation_id']
        self.assertNotEqual(marked['data']['presentation_id'],view['presentation_id'])
        self.assertEqual(self.call('set_line_unreachable',payload)['data']['annotation_id'],annotation)
        summary=self.call('get_coverage_summary',{'cycle_id':f.cycle_id})['data']
        self.assertEqual(summary['projection']['summary']['marked_unreachable'],1)
        self.assertEqual(summary['projection']['summary']['uncovered'],view['projection']['summary']['uncovered'])
        stale=self.call('get_file_coverage',dict(cycle_id=f.cycle_id,page_version=view['page_version'],
                        presentation_id=view['presentation_id'],file_id=f.file_id))
        self.assertEqual(stale['error']['code'],'presentation_expired')
        latest=f.view()
        # A Web co-submitter can revoke the MCP-created UUID, and MCP sees that revision.
        f.write(f.action(latest,annotation=annotation),cookie=f.other_cookie)
        new=self.call('set_line_unreachable',self.payload())['data']['annotation_id']
        old_revoke=self.call('set_line_unreachable',self.payload(annotation=annotation))
        self.assertEqual(old_revoke['error']['code'],'presentation_expired')
        self.assertFalse(self.call('set_line_unreachable',self.payload(annotation=new))['data']['marked'])
        self.assertEqual(f.strict,original)
        with sqlite3.connect(f.runtime.database) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM mr_line_marks').fetchone()[0],2)
            self.assertEqual(db.execute('SELECT created_by FROM mr_line_marks LIMIT 1').fetchone()[0],self.user['id'])

    def test_eligibility_scope_and_concurrent_idempotency(self):
        for line in (2,3,4,5,6,999):
            self.assertEqual(self.call('set_line_unreachable',self.payload(line=line))['error']['code'],'line_not_markable')
        read_only=self.store.create(self.user['id'],'Read',['mcp_read'])['token']; session=self.init(read_only)
        self.assertEqual(self.call('set_line_unreachable',self.payload(),read_only,session)['error']['code'],'insufficient_scope')
        payload=self.payload()
        with ThreadPoolExecutor(4) as pool:
            results=list(pool.map(lambda _:self.call('set_line_unreachable',payload),range(8)))
        self.assertTrue(all(not r['error']['code'] for r in results),results)
        self.assertEqual(len({r['data']['annotation_id'] for r in results}),1)
        with sqlite3.connect(self.f.runtime.database) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM mr_line_marks').fetchone()[0],1)

    def test_edit_restore_and_stale_request_cannot_revive_annotation(self):
        f=self.f; initial=f.view(); annotation=self.call('set_line_unreachable',self.payload(initial))['data']['annotation_id']
        f.show('121',f.git.commit({f.path:f.git.original.replace('execute_01()','changed_01()')}))
        current=self.call('get_coverage_summary',{'cycle_id':f.cycle_id})['data']
        self.assertEqual(current['projection']['summary']['marked_unreachable'],0)
        f.show('122',f.git.a)
        latest=self.call('get_coverage_summary',{'cycle_id':f.cycle_id})['data']
        self.assertEqual(latest['projection']['summary']['marked_unreachable'],0)
        self.assertEqual(self.call('set_line_unreachable',self.payload(initial))['error']['code'],'presentation_expired')
        with sqlite3.connect(f.runtime.database) as db:
            self.assertEqual(db.execute('SELECT status FROM mr_line_marks WHERE id=?',(annotation,)).fetchone()[0],'invalidated')

    def test_review_committed_mark_and_revoke_survive_refresh_failure(self):
        """Only the post-commit read fails; receipts and audit must still describe success."""
        from unittest.mock import patch
        from ioscoverage.server.mcp.service import CoverageMcpService
        from ioscoverage.storage.analysis_state import AnalysisStateStoreError
        failures=(sqlite3.OperationalError('database unavailable'),
                  AnalysisStateStoreError('state_unavailable','state unavailable'))
        for failure in failures:
            with self.subTest(failure=type(failure).__name__):
                with patch.object(CoverageMcpService,'_view',side_effect=failure), self.assertLogs(self.f.logger,level='INFO') as logs:
                    marked=self.call('set_line_unreachable',self.payload())
                self.assertEqual(marked['error']['code'],'',marked)
                receipt=marked['data']; self.assertTrue(receipt['marked'])
                self.assertTrue(receipt['refresh_required']); self.assertIsNone(receipt['presentation_id'])
                events=[json.loads(entry[entry.index('{'):]) for entry in logs.output if '{' in entry]
                self.assertTrue(any(e['event']=='mcp_line_marked' for e in events))
                self.assertFalse(any(e['event']=='mcp_line_mark_rejected' for e in events))
                with sqlite3.connect(self.f.runtime.database) as db:
                    self.assertEqual(db.execute("SELECT status FROM mr_line_marks WHERE id=?",(receipt['annotation_id'],)).fetchone()[0],'active')
                revoke=self.payload(annotation=receipt['annotation_id'])
                with patch.object(CoverageMcpService,'_view',side_effect=failure):
                    revoked=self.call('set_line_unreachable',revoke)
                self.assertEqual(revoked['error']['code'],'',revoked)
                self.assertFalse(revoked['data']['marked']); self.assertTrue(revoked['data']['refresh_required'])
                self.assertEqual(revoked['data']['annotation_id'],receipt['annotation_id'])
                with sqlite3.connect(self.f.runtime.database) as db:
                    self.assertEqual(db.execute("SELECT status FROM mr_line_marks WHERE id=?",(receipt['annotation_id'],)).fetchone()[0],'revoked')


class AndroidMCPMarkTests(android.AndroidMCPTests):
    def test_android_measured_miss_marks_partial_rejects_and_revoke_works(self):
        files=self.call('list_coverage_files',{'cycle_id':self.cid})['data']
        java=next(f for f in files['files'] if f['repo_relative_path']=='Model.java')
        payload=dict(cycle_id=self.cid,page_version=files['page_version'],presentation_id=files['presentation_id'],
                     file_id=java['file_id'],action='mark',line=3)
        self.assertEqual(self.call('set_line_unreachable',payload)['error']['code'],'line_not_markable')
        payload['line']=2
        result=self.call('set_line_unreachable',payload)
        self.assertEqual(result['error']['code'],'',result)
        annotation=result['data']['annotation_id']
        self.assertEqual(self.call('get_coverage_summary',{'cycle_id':self.cid})['data']['projection']['summary']['marked_unreachable'],1)
        payload.update(action='revoke',annotation_id=annotation,page_version=result['data']['page_version'],
                       presentation_id=result['data']['presentation_id'])
        self.assertFalse(self.call('set_line_unreachable',payload)['data']['marked'])
