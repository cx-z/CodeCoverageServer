"""Existing Session authorization exercised through a real isolated HTTP listener."""
import unittest
import time
from dataclasses import asdict
from ioscoverage.memory.config import MemoryMonitoringConfiguration
from ioscoverage.memory.store import MonitorStore
from ioscoverage.memory.summary import Summary
from tests.server.test_multi_user_auth import MultiUserHTTPTests


class MemoryHTTPTests(unittest.TestCase):
    setUp=MultiUserHTTPTests.setUp
    tearDown=MultiUserHTTPTests.tearDown
    request=MultiUserHTTPTests.request
    register=MultiUserHTTPTests.register
    page_request=MultiUserHTTPTests.page_request

    def test_memory_requires_admin_session_even_with_anonymous_read(self):
        _,cookie=self.register('memory-user')
        account=self.server.config.account_store.create_user('memory-admin','password-value','admin')
        token=self.server.config.account_store.create_session(account['id'])['token']
        admin='ios_coverage_session='+token
        for url in ('/admin/memory/','/api/v1/admin/memory','/api/v1/admin/memory?view=cycles',
                    '/api/v1/admin/memory/tasks/'+'a'*32,'/api/v1/admin/memory/cycles/example-cycle'):
            self.assertIn(self.page_request(url)[0],(401,403))
            self.assertEqual(self.page_request(url,cookie=cookie)[0],403)
            self.assertEqual(self.request('GET',url,token=self.operator)[0],403)
        status,_,page=self.page_request('/admin/memory/',cookie=admin)
        self.assertEqual(status,200)
        self.assertIn('Memory monitoring',page)
        self.assertIn('window.MemoryCharts',page)
        self.assertEqual(self.request('GET','/api/v1/admin/memory',cookie=admin)[0],200)
        diagnostic='/api/v1/admin/memory/tasks/'+'a'*32+'/diagnostic'
        self.assertEqual(self.request('POST',diagnostic,{'seconds':1},cookie=admin,origin=False)[0],403)
        self.assertEqual(self.request('POST',diagnostic,{'seconds':True},cookie=admin)[0],400)

    def test_cycle_view_groups_existing_records_and_keeps_task_api(self):
        account=self.server.config.account_store.create_user('cycle-memory-admin','password-value','admin')
        admin='ios_coverage_session='+self.server.config.account_store.create_session(account['id'])['token']
        coverage=self.server.config.coverage_store
        cycle=coverage.create_cycle(dict(schema_version=1,project='ExampleApp',base_sha='a'*40,
                                         head_sha='c'*40,target_branch='main'))['id']
        configuration=MemoryMonitoringConfiguration()
        store=MonitorStore(self.server.config.memory_monitor.root,'fixture',configuration)
        try:
            start=time.time()-10
            store.record(dict(id='fixture',kind='instance',started=start,configuration=asdict(configuration)))
            for index in range(2):
                summary=Summary(configuration.warning_bytes,configuration.limit_bytes)
                identity='execution'+str(index)
                for t in (0,1):
                    point=dict(type='sample',id=identity,instance='fixture',utc=start+index*3+t,
                               mono=index*3+t,interval=1,complete=True,rss=100,footprint=90,members=[])
                    store.append(point);summary.add(point)
                store.record(dict(id=identity,kind='task',instance='fixture',cycle=cycle,
                                  project='Example',platform='ios',started=start+index*3,ended=start+index*3+1,
                                  status='complete',result='success_recomputed',summary=summary.document()))
            store.flush()
            status,_,page=self.request('GET','/api/v1/admin/memory?view=cycles',cookie=admin)
            self.assertEqual(status,200)
            self.assertEqual(page['total'],1)
            self.assertEqual(page['cycles'][0]['attempt_count'],2)
            self.assertEqual(page['cycles'][0]['cycle_status'],'active')
            self.assertEqual(coverage.get_cycle_statuses([]),{})
            self.assertEqual(coverage.get_cycle_statuses(['missing-cycle']),{})
            # Monitoring reads lifecycle metadata without needing an archive/report tree.
            for lifecycle in ('archived','active'):
                with coverage._database() as connection:
                    connection.execute('UPDATE coverage_cycles SET status=? WHERE id=?',(lifecycle,cycle))
                status,_,listing=self.request('GET','/api/v1/admin/memory?view=cycles',cookie=admin)
                self.assertEqual(status,200)
                self.assertEqual(listing['cycles'][0]['cycle_status'],lifecycle)
                self.assertEqual(listing['cycles'][0]['result'],'success_recomputed')
            status,_,detail=self.request('GET','/api/v1/admin/memory/cycles/'+cycle,cookie=admin)
            self.assertEqual(status,200)
            self.assertEqual(detail['summary']['rss']['peak_bytes'],100)
            self.assertEqual({p['id'] for p in detail['curve']['points']},{'execution0','execution1'})
            self.assertEqual(len(self.request('GET','/api/v1/admin/memory',cookie=admin)[2]['tasks']),2)
            self.assertEqual(self.request('GET','/api/v1/admin/memory/tasks/execution0',cookie=admin)[0],200)
            self.assertEqual(self.request('GET','/api/v1/admin/memory?view=invalid',cookie=admin)[0],400)
        finally:
            store.close()
