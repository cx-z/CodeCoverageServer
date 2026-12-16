"""Official MCP SDK acceptance over a real isolated HTTP listener.

Set MCP_SDK_PYTHON to a Python 3.10+ environment with mcp>=1.20 installed.
"""
import os
import subprocess
import unittest
from pathlib import Path
from tests.server import test_multi_user_auth as fixture


@unittest.skipUnless(os.environ.get('MCP_SDK_PYTHON'), 'set MCP_SDK_PYTHON for official SDK acceptance')
class MCPSDKTests(unittest.TestCase):
    setUp=fixture.MultiUserHTTPTests.setUp
    tearDown=fixture.MultiUserHTTPTests.tearDown
    request=fixture.MultiUserHTTPTests.request
    register=fixture.MultiUserHTTPTests.register

    def test_official_sdk_initialize_discover_call(self):
        """Uses SDK session negotiation, typed tool discovery and output schema validation."""
        user,_=self.register('sdk-user')
        token=self.server.config.mcp_token_store.create(user['id'],'SDK',['mcp_read'])['token']
        script='''
import asyncio, json, sys, httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
async def main():
    token=sys.stdin.read()
    async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token},timeout=20) as http:
        async with streamable_http_client(sys.argv[1],http_client=http) as (read,write,_):
            async with ClientSession(read,write) as session:
                await session.initialize()
                tools=await session.list_tools()
                assert len(tools.tools)==9
                result=await session.call_tool('get_capabilities',{})
                assert not result.isError, result
                assert result.structuredContent['data']['operations']['read']
                print('Official MCP SDK: initialize, tools/list (9), tools/call, structured output validated')
asyncio.run(main())
'''
        result=subprocess.run([os.environ['MCP_SDK_PYTHON'],'-c',script,
                               'http://127.0.0.1:%d/mcp'%self.server.server_port],input=token,
                              text=True,capture_output=True,timeout=45)
        self.assertEqual(result.returncode,0,result.stderr)


@unittest.skipUnless(os.environ.get('MCP_SDK_PYTHON'), 'set MCP_SDK_PYTHON for official SDK acceptance')
class MCPFullSDKTests(unittest.TestCase):
    def setUp(self):
        """Starts the real Git/SQLite HTTP fixture for a complete standard-client workflow."""
        from tests.server.test_mcp_queries import MCPQueryTests
        self.f=MCPQueryTests(); self.f.setUp(); self.addCleanup(self.f.doCleanups)

    def test_official_sdk_mr_to_mark_and_revoke(self):
        """Exercises all nine tools, schema checking, source paging, stale identity and writes."""
        import json
        script='''
import asyncio,json,sys,httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
async def main():
    p=json.loads(sys.stdin.read())
    async with httpx.AsyncClient(headers={'Authorization':'Bearer '+p['token']},timeout=25) as http:
        async with streamable_http_client(sys.argv[1],http_client=http) as (read,write,_):
            async with ClientSession(read,write) as session:
                await session.initialize()
                discovered=await session.list_tools()
                assert len(discovered.tools)==9
                async def call(name,arguments={}):
                    r=await session.call_tool(name,arguments)
                    assert not r.isError,(name,r)
                    return r.structuredContent['data']
                await call('get_capabilities')
                cycles=await call('list_cycles',{'project':'ExampleApp','limit':1})
                assert cycles['cycles'][0]['id']==p['cycle']
                mr=await call('resolve_mr',{'mr_url':p['mr']})
                assert mr['cycle']['id']==p['cycle']
                summary=await call('get_coverage_summary',{'cycle_id':p['cycle']})
                await call('get_analysis_status',{'cycle_id':p['cycle']})
                await call('get_build_run_status',{'cycle_id':p['cycle']})
                files=await call('list_coverage_files',{'cycle_id':p['cycle'],'presentation_id':summary['presentation_id']})
                identity=dict(cycle_id=p['cycle'],page_version=files['page_version'],
                              presentation_id=files['presentation_id'],file_id=files['files'][0]['file_id'])
                detail=await call('get_file_coverage',{**identity,'limit':2})
                assert detail['next_cursor']
                await call('get_file_coverage',{**identity,'limit':2,'cursor':detail['next_cursor']})
                line=next(r for r in detail['lines'] if r.get('can_mark_unreachable'))
                payload={**identity,'action':'mark','line':line['new_line_number']}
                marked=await call('set_line_unreachable',payload)
                replay=await call('set_line_unreachable',payload)
                assert replay['annotation_id']==marked['annotation_id']
                assert marked['presentation_id']!=identity['presentation_id']
                stale=await session.call_tool('get_file_coverage',identity)
                assert stale.isError and stale.structuredContent['error']['code']=='presentation_expired'
                current=await call('list_coverage_files',{'cycle_id':p['cycle']})
                identity.update(page_version=current['page_version'],presentation_id=current['presentation_id'])
                row=await call('get_file_coverage',identity)
                assert row['lines'][0]['annotation_id']==marked['annotation_id']
                unmarked=await call('set_line_unreachable',{**identity,'action':'revoke',
                    'line':line['new_line_number'],'annotation_id':marked['annotation_id']})
                assert not unmarked['marked']
                final=await call('get_coverage_summary',{'cycle_id':p['cycle']})
                assert final['formal_report']==summary['formal_report']
                assert final['projection']['summary']['uncovered']==summary['projection']['summary']['uncovered']
                print('Official MCP SDK: all 9 tools, paged source, mark/replay/revoke, stale identity, unchanged formal report: PASS')
asyncio.run(main())
'''
        f=self.f; fixture=f.f
        result=subprocess.run([os.environ['MCP_SDK_PYTHON'],'-c',script,
                              'http://127.0.0.1:%d/mcp'%f.server.server_port],
                              input=json.dumps(dict(token=f.token,cycle=fixture.cycle_id,mr=fixture.gitlab.merge_request.web_url)),
                              capture_output=True,text=True,timeout=90)
        self.assertEqual(result.returncode,0,result.stderr)
