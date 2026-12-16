"""MCP credential management, lifecycle and credential-kind separation."""
import sqlite3
import unittest
from datetime import datetime, timedelta, timezone

from tests.server.test_multi_user_auth import MultiUserHTTPTests
from ioscoverage.storage.accounts import AccountStoreError


class MCPTokenTests(unittest.TestCase):
    setUp = MultiUserHTTPTests.setUp
    tearDown = MultiUserHTTPTests.tearDown
    request = MultiUserHTTPTests.request
    register = MultiUserHTTPTests.register
    page_request = MultiUserHTTPTests.page_request

    def test_management_and_type_isolation(self):
        user, cookie = self.register('mcp-author')
        _, other = self.register('mcp-outsider')
        url='/api/v1/auth/mcp-tokens'
        payload={'label':'AI client','scopes':['mcp_read','mcp_line_mark']}
        for auth in ({}, {'token':self.operator}, {'cookie':cookie,'origin':False}):
            self.assertIn(self.request('POST',url,payload,**auth)[0], (401,403))
        status, _, result=self.request('POST',url,payload,cookie=cookie)
        self.assertEqual(status,201,result)
        token=result['token']; store=self.server.config.mcp_token_store
        self.assertEqual(store.resolve(token)['id'],user['id'])
        self.assertEqual(self.request('GET','/api/v1/cycles',token=token)[0],401)
        page_status,_,page=self.page_request('/settings/mcp/',cookie=cookie)
        self.assertEqual(page_status,200)
        self.assertIn('id="api-key-dialog"',page)
        self.assertIn('value="never" selected',page)
        status,_,workbench=self.page_request('/cycles/',cookie=cookie)
        self.assertEqual(status,200)
        self.assertIn('id="api-keys-open"',workbench)
        self.assertNotIn('MCP Tokens</a>',workbench)
        self.assertIsNone(result['expires_at'])
        listed=self.request('GET',url,cookie=cookie)[2]['tokens']
        self.assertNotIn(token,str(listed)); self.assertEqual(len(listed),1)
        self.assertEqual(self.request('GET',url,cookie=other)[2]['tokens'],[])
        revoke=url+'/'+result['id']+'/revoke'
        self.assertEqual(self.request('POST',revoke,{},cookie=other)[0],400)
        self.assertEqual(self.request('POST',revoke,{},cookie=cookie)[0],200)
        self.assertIsNone(store.resolve(token))
        with sqlite3.connect(store.database_path) as db:
            self.assertNotIn(token,str(db.execute('SELECT * FROM mcp_tokens').fetchall()))

    def test_expiration_disable_reset_and_scopes(self):
        user,cookie=self.register('mcp-lifecycle')
        store=self.server.config.mcp_token_store
        for scopes in ([],['mcp_line_mark'],['operator'],['mcp_read','mcp_read']):
            with self.assertRaises(AccountStoreError): store.create(user['id'],'test',scopes)
        future=datetime.now(timezone.utc)+timedelta(seconds=10)
        token=store.create(user['id'],'test',['mcp_read'],future.isoformat())['token']
        self.assertIsNotNone(store.resolve(token))
        store.clock=lambda: future+timedelta(seconds=1)
        self.assertIsNone(store.resolve(token))
        store.clock=lambda: datetime.now(timezone.utc)
        accounts=self.server.config.account_store
        for action in ('disable','reset'):
            token=store.create(user['id'],'test',['mcp_read'])['token']
            if action=='disable':
                accounts.set_status(user['id'],'disabled'); accounts.set_status(user['id'],'active')
            else: accounts.reset_password(user['id'],'new-password-value')
            self.assertIsNone(store.resolve(token))

    def test_admin_revoke_and_invalid_creation(self):
        user,cookie=self.register('mcp-owner')
        admin=self.server.config.account_store.create_user('mcp-admin','password-value','admin')
        session=self.server.config.account_store.create_session(admin['id'])
        admin_cookie='ios_coverage_session='+session['token']
        url='/api/v1/auth/mcp-tokens'
        for payload in ({'label':'test','scopes':['mcp_read'],'expires_at':'tomorrow'},
                        {'label':'test','scopes':['mcp_read'],'user_id':admin['id']}):
            self.assertEqual(self.request('POST',url,payload,cookie=cookie)[0],400)
        token=self.request('POST',url,{'label':'test','scopes':['mcp_read']},cookie=cookie)[2]
        self.assertEqual(len(self.request('GET',url+'?all=true',cookie=admin_cookie)[2]['tokens']),1)
        self.assertEqual(self.request('POST',url+'/'+token['id']+'/revoke',{},cookie=admin_cookie)[0],200)
        self.assertIsNone(self.server.config.mcp_token_store.resolve(token['token']))

    def test_review_history_is_paged_without_deleting_revoked_credentials(self):
        """The active-key limit cannot bound lifetime history; both inventories need paging."""
        import urllib.parse
        user,cookie=self.register('history-owner')
        other,other_cookie=self.register('history-other')
        store=self.server.config.mcp_token_store
        for number in range(61):
            created=store.create(user['id'],'History '+str(number),['mcp_read'])
            store.revoke(created['id'],user['id'])
        url='/api/v1/auth/mcp-tokens'
        first=self.request('GET',url+'?limit=20',cookie=cookie)[2]
        self.assertEqual(len(first['tokens']),20,first)
        cursor=first['next_cursor']; seen=[row['id'] for row in first['tokens']]
        while cursor:
            result=self.request('GET',url+'?limit=20&cursor='+urllib.parse.quote(cursor),cookie=cookie)[2]
            self.assertLessEqual(len(result['tokens']),20)
            seen.extend(row['id'] for row in result['tokens']); cursor=result['next_cursor']
        self.assertEqual(len(seen),61); self.assertEqual(len(set(seen)),61)
        self.assertEqual(self.request('GET',url+'?cursor='+first['next_cursor'],cookie=other_cookie)[0],400)
        for query in ('limit=101','limit=0','limit=1&limit=2','unexpected=true'):
            self.assertEqual(self.request('GET',url+'?'+query,cookie=cookie)[0],400)
        admin=self.server.config.account_store.create_user('history-admin','password-value','admin')
        session=self.server.config.account_store.create_session(admin['id'])
        admin_cookie='ios_coverage_session='+session['token']
        result=self.request('GET',url+'?all=true&limit=10',cookie=admin_cookie)[2]
        self.assertEqual(len(result['tokens']),10); self.assertTrue(result['next_cursor'])
        self.assertTrue(all(row['username']=='history-owner' for row in result['tokens']))
        self.assertEqual(self.request('GET',url+'?all=true',cookie=cookie)[0],400)
        with sqlite3.connect(store.database_path) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM mcp_tokens').fetchone()[0],61)

    def test_review_management_rejects_deep_json_with_stable_response(self):
        import http.client
        _,cookie=self.register('deep-json-owner')
        body=b'{"label":'+b'['*1100+b'0'+b']'*1100+b',"scopes":["mcp_read"]}'
        connection=http.client.HTTPConnection('127.0.0.1',self.server.server_port,timeout=5)
        connection.request('POST','/api/v1/auth/mcp-tokens',body=body,headers={'Cookie':cookie,
            'Content-Type':'application/json','Origin':'http://127.0.0.1:'+str(self.server.server_port)})
        response=connection.getresponse()
        self.assertEqual(response.status,400)
        import json
        self.assertEqual(json.loads(response.read())['error'],'invalid_fields')
        connection.close()
