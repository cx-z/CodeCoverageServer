"""Actual HTTP/file/MCP consumers drain before automatic archive retirement."""

import http.client
import json
import socket
import threading
import unittest
from unittest.mock import patch

from ioscoverage.server.bootstrap import create_server
from ioscoverage.server.http.router import ProbeRequestHandler
from ioscoverage.server.mr_finalization import MRFinalizer
from ioscoverage.lifecycle.reader_gate import request_reader
from tests.lifecycle import test_mr_automatic_retirement as fixtures
from tests.server import test_mcp_queries as mcp


class OnlineConsumerTests(unittest.TestCase):
    setUp=fixtures.AutomaticRetirementTests.setUp
    diff=fixtures.AutomaticRetirementTests.diff
    new_resolver=fixtures.AutomaticRetirementTests.new_resolver
    register=fixtures.AutomaticRetirementTests.register
    upload=fixtures.AutomaticRetirementTests.upload
    close=fixtures.AutomaticRetirementTests.close
    formal=fixtures.AutomaticRetirementTests.formal
    rpc=mcp.MCPQueryTests.rpc
    init=mcp.MCPQueryTests.init
    call=mcp.MCPQueryTests.call

    def _consumer_server(self):
        """Start only a disposable listener; share its gate with lifecycle maintenance."""
        self.server=create_server('127.0.0.1',0,'isolated-test-operator',self.paths,self.registry,
            gitlab_mr_client=self.client,anonymous_read=True,start_analysis_scheduler=False,enable_repository_sync=False)
        thread=threading.Thread(target=self.server.serve_forever)
        thread.start()
        def stop():
            self.server.shutdown()
            self.server.server_close()
            thread.join(5)
        self.addCleanup(stop)
        self.store=self.server.config.coverage_store
        self.reports=self.server.config.report_store
        self.finalizer=MRFinalizer(self.store,self.client,self.scheduler,self.lock,self.sync)
        return self.server

    def _get(self, path):
        connection=http.client.HTTPConnection(*self.server.server_address,timeout=3)
        try:
            connection.request('GET',path)
            response=connection.getresponse()
            return response.status,json.loads(response.read())
        finally:
            connection.close()

    def test_incomplete_unauthenticated_login_does_not_pin_retirement_or_health(self):
        server=self._consumer_server()
        entered=threading.Event()
        original=ProbeRequestHandler._read_json_body
        def read(handler):
            if handler.path=='/api/v1/auth/login':
                entered.set()
            return original(handler)
        with patch.object(ProbeRequestHandler,'_read_json_body',read):
            connection=socket.create_connection(server.server_address,timeout=3)
            try:
                connection.sendall(b'POST /api/v1/auth/login HTTP/1.0\r\nHost: localhost\r\nOrigin: http://localhost\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n{')
                self.assertTrue(entered.wait(2))
                self.assertEqual(self.store.reader_gate._readers,0)
                self.close()
                self.finalizer.finalize(self.cycle,1)
                result=self.finalizer.retire(self.cycle,1)
                self.assertTrue(result['verification']['complete'])
                self.assertEqual(self._get('/health')[0],200)
            finally:
                connection.close()

    def test_socket_idle_deadline_closes_an_incomplete_body(self):
        server=self._consumer_server()
        with patch('ioscoverage.server.http.router.REQUEST_IO_TIMEOUT_SECONDS',.1):
            connection=socket.create_connection(server.server_address,timeout=2)
            try:
                connection.sendall(b'POST /api/v1/auth/login HTTP/1.0\r\nHost: localhost\r\nOrigin: http://localhost\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n{')
                self.assertEqual(connection.recv(4096),b'')
                self.assertEqual(self.store.reader_gate._readers,0)
                self.assertEqual(self._get('/health')[0],200)
            finally:
                connection.close()

    def test_coverage_wait_returns_retryable_503_while_health_remains_available(self):
        self._consumer_server()
        self.store.reader_gate.wait_seconds=.05
        with self.store.reader_gate.drain():
            status,body=self._get('/api/v1/cycles/'+self.cycle+'/report')
            self.assertEqual(status,503)
            self.assertEqual(body['error'],'reader_maintenance_busy')
            self.assertEqual(self._get('/health')[0],200)

    def test_stalled_response_write_releases_its_real_reader_after_io_timeout(self):
        server=self._consumer_server()
        entered,finished=threading.Event(),threading.Event()
        from http import HTTPStatus
        # Actual socket writes must time out, not release a lease while still reading files.
        def send_report(handler,cycle_id):
            handler.connection.setsockopt(socket.SOL_SOCKET,socket.SO_SNDBUF,4096)
            try:
                entered.set()
                handler._send_json(HTTPStatus.OK,{'body':'x'*(8*1024*1024)})
            finally:
                finished.set()
        with patch('ioscoverage.server.http.router.REQUEST_IO_TIMEOUT_SECONDS',.15),patch.object(
                ProbeRequestHandler,'_handle_report_get',request_reader(send_report)):
            connection=socket.create_connection(server.server_address,timeout=3)
            connection.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,4096)
            try:
                connection.sendall(('GET /api/v1/cycles/'+self.cycle+'/report HTTP/1.0\r\nHost: localhost\r\n\r\n').encode())
                self.assertTrue(entered.wait(2))
                self.assertTrue(finished.wait(3))
                with self.store.reader_gate.drain():
                    self.assertEqual(self.store.reader_gate._readers,0)
            finally:
                connection.close()

    def test_started_http_file_and_mcp_requests_finish_before_reference_switch_and_deletion(self):
        manifest,_,_=self.register()
        self.upload(manifest['build_id'])
        self.formal(manifest['build_id'])
        server=self.server=create_server('127.0.0.1',0,'isolated-test-operator',self.paths,self.registry,
            gitlab_mr_client=self.client,anonymous_read=True,start_analysis_scheduler=False,enable_repository_sync=False)
        thread=threading.Thread(target=server.serve_forever)
        thread.start()
        def stop():
            server.shutdown()
            server.server_close()
            thread.join(5)
        self.addCleanup(stop)
        self.store=server.config.coverage_store
        self.reports=server.config.report_store
        self.resolver=server.config.merge_request_coverage_resolver
        self.finalizer=MRFinalizer(self.store,self.client,self.scheduler,self.lock,self.sync)
        user=server.config.account_store.create_user('archive-reader','fixture-password','admin')
        self.token=server.config.mcp_token_store.create(user['id'],'retirement-test',['mcp_read'])['token']
        self.session=self.init(self.token)
        before=self.call('get_coverage_summary',{'cycle_id':self.cycle})
        self.assertEqual(before['error']['code'],'',before)
        files=self.call('list_coverage_files',{'cycle_id':self.cycle})['data']
        file=files['files'][0]
        identity=dict(cycle_id=self.cycle,page_version=files['page_version'],presentation_id=files['presentation_id'],file_id=file['file_id'])
        formal=self.reports.get_report(self.cycle)
        formal_file=formal['files'][0]['file_id']
        entered=[threading.Event() for _ in range(3)]
        release=threading.Event()
        finished=threading.Event()
        results=[]
        errors=[]
        original_send=ProbeRequestHandler._send_json
        original_page=self.resolver.cycle_presentation_file_page
        def send(handler,status,document,*args,**kwargs):
            if handler.path.endswith('/report'):
                entered[0].set()
                release.wait(5)
            elif '/report/files/' in handler.path:
                entered[1].set()
                release.wait(5)
            return original_send(handler,status,document,*args,**kwargs)
        def page(*args,**kwargs):
            entered[2].set()
            release.wait(5)
            return original_page(*args,**kwargs)
        def get(suffix):
            try:
                connection=http.client.HTTPConnection(*server.server_address,timeout=10)
                connection.request('GET','/api/v1/cycles/'+self.cycle+suffix)
                response=connection.getresponse()
                results.append((response.status,json.loads(response.read())))
                connection.close()
            except Exception as error:
                errors.append(error)
        def tool():
            try:
                results.append(self.call('get_file_coverage',identity))
            except Exception as error:
                errors.append(error)
        def end():
            try:
                self.close()
                self.finalizer.finalize(self.cycle,1)
                self.finalizer.retire(self.cycle,1)
                finished.set()
            except Exception as error:
                errors.append(error)
        with patch.object(ProbeRequestHandler,'_send_json',send),patch.object(self.resolver,'cycle_presentation_file_page',page):
            readers=[threading.Thread(target=get,args=('/report',)),
                     threading.Thread(target=get,args=('/report/files/'+formal_file,)),threading.Thread(target=tool)]
            for reader in readers:
                reader.start()
            try:
                self.assertTrue(all(event.wait(3) for event in entered))
                worker=threading.Thread(target=end)
                worker.start()
                self.assertFalse(finished.wait(.1))
                self.assertTrue((self.paths.data_dir/'cycles'/self.cycle/'builds'/manifest['build_id']/'artifacts').exists())
                self.assertEqual(self.store.get_round(self.cycle)['lifecycle'],'finalizing')
            finally:
                release.set()
                for reader in readers:
                    reader.join(10)
            worker.join(10)
        self.assertFalse(errors,errors)
        self.assertTrue(finished.is_set())
        self.assertEqual([r[0] for r in results if isinstance(r,tuple)],[200,200])
        tool_result=next(r for r in results if isinstance(r,dict))
        self.assertEqual(tool_result['error']['code'],'',tool_result)
        self.assertTrue(tool_result['data']['lines'])
        self.assertEqual(self.store.retirement_status(self.store.get_round(self.cycle)),'complete')
        self.client.error=RuntimeError('cold offline read')
        # Discard all issued live and archived snapshots, then read every file/line over MCP.
        server.config.merge_request_coverage_resolver._presentations.clear()
        server.config.merge_request_coverage_resolver._mark_presentations.clear()
        summary=self.call('get_coverage_summary',{'cycle_id':self.cycle})
        self.assertEqual(summary['data']['retirement_status'],'complete',summary)
        self.assertEqual(summary['data']['projection']['summary'],before['data']['projection']['summary'])
        files=self.call('list_coverage_files',{'cycle_id':self.cycle})['data']
        for file in files['files']:
            detail=self.call('get_file_coverage',dict(cycle_id=self.cycle,page_version=files['page_version'],
                presentation_id=files['presentation_id'],file_id=file['file_id']))
            self.assertEqual(detail['error']['code'],'',detail)
            self.assertEqual(len(detail['data']['lines']),detail['data']['total'])
