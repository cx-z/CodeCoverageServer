"""Streamable HTTP JSON responses on the existing threaded HTTP listener."""
import json
import time
from http import HTTPStatus
from urllib.parse import urlsplit

from ioscoverage.server.mcp.auth import resolve
from ioscoverage.server.mcp.tools import SCHEMAS, definitions, validate_call
from ioscoverage.server.mcp.validation import strict_json
from ioscoverage.storage.coverage_store import CoverageStoreError

PROTOCOLS = ('2025-11-25', '2025-06-18', '2025-03-26')
MAX_REQUEST_BYTES = 65536
MAX_RESPONSE_BYTES = 512 * 1024


class MCPTransportMixin:
    """Owns framing and protocol conversion only; domain calls belong to the service."""

    def _handle_mcp(self):
        """Authenticates before reading a bounded body and handles the MCP lifecycle."""
        from ioscoverage.server.mcp.service import CoverageMcpService
        if self.command not in ('POST', 'GET', 'DELETE'):
            self._send_json(HTTPStatus.METHOD_NOT_ALLOWED, {'error':'method_not_allowed'}, {'Allow':'POST, DELETE'})
            return
        for header in ('Authorization','Content-Length','Content-Type','Mcp-Session-Id','MCP-Protocol-Version','Origin','Host'):
            if len(self.headers.get_all(header) or []) > 1:
                self._send_json(HTTPStatus.BAD_REQUEST, {'error':'duplicate_header'})
                return
        authenticated = resolve(self.config, self.headers)
        if authenticated is None:
            self._send_json(HTTPStatus.UNAUTHORIZED, {'error':'invalid_token'}, {'WWW-Authenticate':'Bearer'})
            return
        principal, owner = authenticated
        if 'mcp_read' not in principal.scopes:
            self._send_json(HTTPStatus.FORBIDDEN, {'error':'insufficient_scope'})
            return
        if self.headers.get('Origin') and not self._require_same_origin_for_session_write():
            return
        sessions = self.server.mcp_sessions
        session = self.headers.get('Mcp-Session-Id')
        item = sessions.use(session, owner) if session else None
        if session and item is None:
            self._send_json(HTTPStatus.NOT_FOUND, {'error':'session_not_found'})
            return
        if self.command == 'DELETE':
            if not item:
                self._send_json(HTTPStatus.BAD_REQUEST, {'error':'session_required'})
            else:
                sessions.use(session, owner, delete=True)
                self._send_response(HTTPStatus.NO_CONTENT, 'application/json', b'')
            return
        if self.command == 'GET':
            self._send_json(HTTPStatus.METHOD_NOT_ALLOWED, {'error':'stream_not_supported'}, {'Allow':'POST, DELETE'})
            return
        accept = self.headers.get('Accept','')
        if 'application/json' not in accept or 'text/event-stream' not in accept:
            self._send_json(HTTPStatus.NOT_ACCEPTABLE, {'error':'accept_required'})
            return
        if self.headers.get('Content-Type','').split(';')[0].strip().lower() != 'application/json':
            self._send_json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {'error':'json_required'})
            return
        lengths = self.headers.get_all('Content-Length') or []
        length = self._parse_content_length()
        if (len(lengths) != 1 or self.headers.get('Transfer-Encoding') or length is None
                or not 0 < length <= MAX_REQUEST_BYTES):
            self._send_json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {'error':'invalid_request_size'})
            return
        self.connection.settimeout(15)
        try:
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ValueError()
            request = strict_json(raw.decode('utf-8'))
        except (ValueError, UnicodeError, RecursionError, OSError):
            self._mcp_error(None, -32700, 'Invalid JSON')
            return
        if (not isinstance(request, dict) or request.get('jsonrpc') != '2.0'
                or not isinstance(request.get('method'), str)
                or not set(request) <= {'jsonrpc','id','method','params'}
                or 'id' in request and type(request['id']) not in (str,int)
                or not isinstance(request.get('params',{}),dict)):
            self._mcp_error(None, -32600, 'Invalid Request')
            return
        method = request['method']; rid = request.get('id'); params = request.get('params',{})
        if rid is None and not method.startswith('notifications/'):
            self._mcp_error(None,-32600,'Requests require an id')
            return
        if method == 'initialize':
            if (rid is None or session or not {'protocolVersion','capabilities','clientInfo'} <= set(params)
                    or not isinstance(params.get('protocolVersion'),str)
                    or not isinstance(params.get('capabilities'),dict)
                    or not isinstance(params.get('clientInfo'),dict)
                    or not all(isinstance(params['clientInfo'].get(k),str) for k in ('name','version'))):
                self._mcp_error(rid,-32602,'Invalid initialization')
                return
            protocol = params['protocolVersion'] if params['protocolVersion'] in PROTOCOLS else PROTOCOLS[0]
            session = sessions.create(owner, protocol)
            if session is None:
                self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {'error':'session_limit'})
                return
            self._mcp_result(rid, dict(protocolVersion=protocol, capabilities={'tools':{'listChanged':False}},
                serverInfo={'name':'CodeCoverageHub','version':'1.0'},
                instructions='Read capability limits and preserve presentation identities. Mark only user-selected lines.'),
                {'Mcp-Session-Id':session})
            return
        if not item:
            self._send_json(HTTPStatus.BAD_REQUEST, {'error':'session_required'})
            return
        if self.headers.get('MCP-Protocol-Version', '2025-03-26') != item[1]:
            self._send_json(HTTPStatus.BAD_REQUEST, {'error':'protocol_version_mismatch'})
            return
        if method == 'notifications/initialized' and rid is None:
            sessions.use(session,owner,initialized=True)
        elif method.startswith('notifications/') and rid is None:
            pass  # Cancellation cannot undo committed domain work; no requests are retained.
        elif not item[3]:
            self._mcp_error(rid,-32600,'Session is not initialized'); return
        elif method == 'ping':
            self._mcp_result(rid,{}); return
        elif method == 'tools/list':
            if params:
                self._mcp_error(rid,-32602,'Invalid tool list parameters'); return
            self._mcp_result(rid,{'tools':definitions()}); return
        elif method == 'tools/call':
            if (not {'name'} <= set(params) or not set(params) <= {'name','arguments','_meta'}
                    or not isinstance(params['name'],str)):
                self._mcp_error(rid,-32602,'Invalid tool parameters'); return
            try:
                validate_call(params['name'], params.get('arguments',{}))
            except CoverageStoreError:
                if params['name'] in SCHEMAS:
                    fields=dict(tool=params['name'],user_id=principal.user_id,result_code='invalid_fields')
                    self._log_event('mcp_request_started',**fields)
                    counters=self.server.mcp_metrics.record(params['name'],True,0.0,False)
                    self._log_event('mcp_request_finished',**fields,duration_ms=0.0,truncated=False,**counters)
                    if params['name']=='set_line_unreachable':
                        self._log_event('mcp_line_mark_rejected',**fields)
                self._mcp_error(rid,-32602,'Invalid tool parameters'); return
            tool = params['name']; arguments = params.get('arguments',{})
            fields = dict(tool=tool,user_id=principal.user_id,cycle_id=arguments.get('cycle_id'))
            self._log_event('mcp_request_started', **fields)
            started = time.monotonic()
            if not self.server.mcp_request_slots.acquire(blocking=False):
                from ioscoverage.server.mcp.service import envelope
                result=envelope(arguments.get('cycle_id'),'mcp_transport',code='server_busy',retryable=True,next_action='Retry later')
            else:
                try:
                    result = CoverageMcpService(self.config, principal).call(tool, arguments)
                finally:
                    self.server.mcp_request_slots.release()
            failed = bool(result['error']['code'])
            elapsed=round((time.monotonic()-started)*1000,2)
            truncated=bool(result['data'].get('next_cursor'))
            counters=self.server.mcp_metrics.record(tool,failed,elapsed,truncated)
            self._log_event('mcp_request_finished', **fields, result_code=result['error']['code'] or 'ok',
                            duration_ms=elapsed,truncated=truncated,**counters)
            if tool == 'set_line_unreachable':
                self._log_event('mcp_line_mark_rejected' if failed else 'mcp_line_marked', **fields,
                    action=arguments['action'], page_version=arguments['page_version'],
                    presentation_id=arguments['presentation_id'],file_id=arguments['file_id'],line=arguments['line'],
                    annotation_id=result['data'].get('annotation_id'),result_code=result['error']['code'] or 'ok')
            self._mcp_result(rid,{'content':[{'type':'text','text':json.dumps(result,ensure_ascii=False,allow_nan=False)}],
                                  'structuredContent':result,'isError':failed}); return
        else:
            self._mcp_error(rid,-32601,'Method not found'); return
        self._send_response(HTTPStatus.ACCEPTED,'application/json',b'')

    def _mcp_error(self, rid, code, message):
        """Returns safe JSON-RPC errors without parser details or raw arguments."""
        self._send_json(HTTPStatus.OK,dict(jsonrpc='2.0',id=rid,error=dict(code=code,message=message)))

    def _mcp_result(self, rid, result, headers=None):
        """Bounds the complete wire envelope including text and structured copies."""
        document=dict(jsonrpc='2.0',id=rid,result=result)
        size=len(json.dumps(document,ensure_ascii=False,allow_nan=False).encode())
        if size > MAX_RESPONSE_BYTES:
            self._mcp_error(rid,-32603,'Response limit exceeded; request a smaller page')
            return
        self._send_json(HTTPStatus.OK,document,headers)
