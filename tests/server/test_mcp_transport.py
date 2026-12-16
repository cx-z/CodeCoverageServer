"""Real HTTP protocol framing, sessions, validation and authentication."""
import http.client
import json
import unittest
from concurrent.futures import ThreadPoolExecutor

from tests.server.test_multi_user_auth import MultiUserHTTPTests


class MCPTransportTests(unittest.TestCase):
    setUp = MultiUserHTTPTests.setUp
    tearDown = MultiUserHTTPTests.tearDown
    request = MultiUserHTTPTests.request
    register = MultiUserHTTPTests.register

    def credential(self):
        """Creates a user-scoped test credential without touching real runtime data."""
        user,_=self.register('protocol-user')
        return self.server.config.mcp_token_store.create(user['id'],'SDK',['mcp_read'])['token']

    def rpc(self, payload, *, token=None, session=None, method='POST', raw=None, extra=None):
        """Sends actual protocol bytes to the isolated listener."""
        headers={'Content-Type':'application/json','Accept':'application/json, text/event-stream'}
        if token: headers['Authorization']='Bearer '+token
        if session: headers.update({'Mcp-Session-Id':session,'MCP-Protocol-Version':'2025-06-18'})
        headers.update(extra or {})
        body=raw if raw is not None else json.dumps(payload).encode()
        connection=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=5)
        connection.request(method,'/mcp',body=body,headers=headers)
        response=connection.getresponse(); data=response.read()
        result=response.status,dict(response.getheaders()),json.loads(data) if data else {}
        connection.close(); return result

    def init(self, token):
        """Completes standard initialization and retains the opaque session header."""
        status,headers,body=self.rpc(dict(jsonrpc='2.0',id=1,method='initialize',params=dict(
            protocolVersion='2025-06-18',clientInfo=dict(name='test',version='1'),capabilities={})),token=token)
        self.assertEqual(status,200,body); session=headers['Mcp-Session-Id']
        self.assertEqual(self.rpc(dict(jsonrpc='2.0',method='notifications/initialized'),token=token,session=session)[0],202)
        return session

    def test_lifecycle_auth_and_concurrent_calls(self):
        token=self.credential(); session=self.init(token)
        call=dict(jsonrpc='2.0',id=2,method='tools/list')
        self.assertEqual(len(self.rpc(call,token=token,session=session)[2]['result']['tools']),9)
        capability=dict(jsonrpc='2.0',id=3,method='tools/call',params=dict(name='get_capabilities',arguments={}))
        with ThreadPoolExecutor(4) as pool:
            results=list(pool.map(lambda _:self.rpc(capability,token=token,session=session),range(8)))
        self.assertTrue(all(r[2]['result']['structuredContent']['data']['operations']['read'] for r in results))
        for credential in (None,self.operator,self.packaging,self.run_upload):
            self.assertEqual(self.rpc(call,token=credential,session=session)[0],401)
        self.assertEqual(self.rpc(call,token=token,session=session,method='GET')[0],405)
        self.assertEqual(self.rpc(call,token=token,session=session,method='DELETE')[0],204)
        self.assertEqual(self.rpc(call,token=token,session=session)[0],404)

    def test_strict_json_and_every_tool_schema(self):
        token=self.credential(); session=self.init(token)
        for raw in (b'{"jsonrpc":"2.0","id":1,"method":"ping","id":2}',b'{"x":NaN}',b'[]'):
            self.assertIn(self.rpc({},token=token,session=session,raw=raw)[2]['error']['code'],(-32700,-32600))
        from ioscoverage.server.mcp.tools import SCHEMAS
        for name in SCHEMAS:
            body=self.rpc(dict(jsonrpc='2.0',id=4,method='tools/call',params=dict(name=name,arguments={'evil':'/etc/passwd'})),token=token,session=session)[2]
            self.assertEqual(body['error']['code'],-32602,name)
        self.assertEqual(self.rpc({},token=token,session=session,raw=b'x'*65537)[0],413)
        self.assertEqual(self.rpc({},token=token,session=session,extra={'Origin':'https://evil.example'})[0],403)

    def test_revocation_is_checked_per_request_and_sessions_are_token_bound(self):
        token=self.credential(); session=self.init(token)
        store=self.server.config.mcp_token_store
        user=store.resolve(token)
        second=store.create(user['id'],'other',['mcp_read'])['token']
        self.assertEqual(self.rpc(dict(jsonrpc='2.0',id=2,method='ping'),token=second,session=session)[0],404)
        store.revoke(user['token_sha256'],user['id'])
        self.assertEqual(self.rpc(dict(jsonrpc='2.0',id=2,method='ping'),token=token,session=session)[0],401)

    def test_missing_ids_unknown_methods_protocol_and_pressure(self):
        """Notifications cannot invoke tools, and bounded slots fail without domain work."""
        token=self.credential(); session=self.init(token)
        request=dict(jsonrpc='2.0',id=5,method='tools/call',params=dict(name='get_capabilities',arguments={}))
        noid={k:v for k,v in request.items() if k!='id'}
        self.assertEqual(self.rpc(noid,token=token,session=session)[2]['error']['code'],-32600)
        unknown={**request,'method':'resources/list'}
        self.assertEqual(self.rpc(unknown,token=token,session=session)[2]['error']['code'],-32601)
        self.assertEqual(self.rpc(request,token=token,session=session,extra={'MCP-Protocol-Version':'bogus'})[0],400)
        for _ in range(8): self.server.mcp_request_slots.acquire()
        try:
            result=self.rpc(request,token=token,session=session)[2]['result']
            self.assertTrue(result['isError']); self.assertEqual(result['structuredContent']['error']['code'],'server_busy')
        finally:
            for _ in range(8): self.server.mcp_request_slots.release()
        self.assertFalse(self.rpc(request,token=token,session=session)[2]['result']['isError'])

    def test_interrupted_body_and_disconnected_client_do_not_break_service(self):
        """Exercises actual socket closure; no request body or secret enters diagnostics."""
        import socket
        token=self.credential(); session=self.init(token)
        connection=socket.create_connection(('127.0.0.1',self.server.server_port),timeout=3)
        headers=('POST /mcp HTTP/1.0\r\nHost: localhost\r\nAuthorization: Bearer '+token+
            '\r\nContent-Type: application/json\r\nAccept: application/json, text/event-stream\r\nContent-Length: 100\r\n\r\n{}')
        connection.sendall(headers.encode()); connection.shutdown(socket.SHUT_WR)
        data=b''
        while True:
            part=connection.recv(4096)
            if not part: break
            data+=part
        connection.close()
        self.assertIn(b'-32700',data)
        self.assertNotIn(token.encode(),data)
        connection=socket.create_connection(('127.0.0.1',self.server.server_port),timeout=3)
        connection.sendall(b'POST /mcp HTTP/1.0\r\n'); connection.close()
        self.assertEqual(self.rpc(dict(jsonrpc='2.0',id=6,method='ping'),token=token,session=session)[0],200)

    def test_review_rejects_invalid_unicode_nonfinite_and_deep_json(self):
        """Actual wire bytes must fail stably before response encoding or session allocation."""
        token=self.credential(); session=self.init(token)
        malformed=(
            b'{"jsonrpc":"2.0","id":"\\ud800","method":"ping"}',
            b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"value":1e999}}',
            b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"value":NaN}}',
            b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"value":'+b'['*1100+b'0'+b']'*1100+b'}}',
        )
        for raw in malformed:
            with self.subTest(raw=raw[:60]):
                status,_,body=self.rpc({},token=token,session=session,raw=raw)
                self.assertEqual(status,200)
                self.assertEqual(body['error']['code'],-32700)
        overflow=b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","clientInfo":{"name":"test","version":"1"},"capabilities":{"x":1e999}}}'
        self.assertEqual(self.rpc({},token=token,raw=overflow)[2]['error']['code'],-32700)
        self.assertEqual(self.rpc(dict(jsonrpc='2.0',id=9,method='ping'),token=token,session=session)[2]['result'],{})

    def test_review_patch_cannot_allocate_or_use_mcp_sessions(self):
        """Unsupported HTTP methods never initialize or execute protocol operations."""
        token=self.credential()
        initialize=dict(jsonrpc='2.0',id=1,method='initialize',params=dict(protocolVersion='2025-06-18',
            capabilities={},clientInfo=dict(name='test',version='1')))
        status,headers,_=self.rpc(initialize,token=token,method='PATCH')
        self.assertEqual(status,405)
        self.assertNotIn('Mcp-Session-Id',headers)
        session=self.init(token)
        request=dict(jsonrpc='2.0',id=2,method='tools/call',params=dict(name='get_capabilities',arguments={}))
        self.assertEqual(self.rpc(request,token=token,session=session,method='PATCH')[0],405)
