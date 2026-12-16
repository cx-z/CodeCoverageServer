"""Session-only credential management; MCP credentials never grant token creation."""
from http import HTTPStatus
from urllib.parse import parse_qs, urlsplit

from ioscoverage.server.mcp.validation import strict_json
from ioscoverage.server.mcp.pagination import binding, decode, encode
from ioscoverage.storage.coverage_store import CoverageStoreError
from ioscoverage.storage.accounts import AccountStoreError
from ioscoverage.web.pages.mcp_tokens import render_mcp_tokens_page


class MCPTokenRoutesMixin:
    """Converts same-origin Web requests into user credential lifecycle operations."""

    def _handle_mcp_token_page(self):
        """Serves a data-free management shell to an authenticated browser."""
        if self._require_web_user() is not None:
            self._send_html(HTTPStatus.OK, render_mcp_tokens_page())

    def _handle_mcp_tokens(self, principal, token_id=None):
        """Lists safe metadata, creates once, or revokes an owned/admin credential."""
        store = self.config.mcp_token_store
        if store is None:
            self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {'error': 'token_store_unavailable'})
            return
        try:
            if self.command == 'GET':
                query = urlsplit(self.path).query
                if len(query) > 4096:
                    raise ValueError('query is too long')
                fields = parse_qs(query, keep_blank_values=True, max_num_fields=3)
                if not set(fields) <= {'all','limit','cursor'} or any(len(v)!=1 for v in fields.values()):
                    raise ValueError('invalid query fields')
                all_users = fields.get('all',['false'])[0]
                if all_users not in ('true','false') or all_users=='true' and principal.role!='admin':
                    raise ValueError('invalid owner scope')
                limit_text = fields.get('limit',['50'])[0]
                if not limit_text.isascii() or not limit_text.isdigit() or len(limit_text)>3:
                    raise ValueError('invalid page size')
                limit = int(limit_text)
                cursor = fields.get('cursor',[None])[0]
                if cursor is not None and not 1 <= len(cursor) <= 2048:
                    raise ValueError('invalid cursor')
                bound = binding(principal.user_id,'mcp_token_history',{'all':all_users=='true'})
                position = decode(self.config.token,bound,cursor,None)
                tokens, next_position = store.list(principal.user_id,admin=all_users=='true',limit=limit,before=position)
                result = {'tokens':tokens,'next_cursor':encode(self.config.token,bound,next_position)
                          if next_position is not None else None}
            elif token_id:
                payload = self._read_mcp_management_json()
                if payload:
                    raise AccountStoreError('invalid_fields', 'revoke accepts an empty object')
                store.revoke(token_id, principal.user_id, admin=principal.role == 'admin')
                result = {'status': 'revoked'}
            else:
                payload = self._read_mcp_management_json()
                if not {'label','scopes'} <= set(payload) or not set(payload) <= {'label','scopes','expires_at'}:
                    raise AccountStoreError('invalid_fields', 'token fields are invalid')
                result = store.create(principal.user_id, **payload)
        except (AccountStoreError, CoverageStoreError, ValueError, UnicodeError, RecursionError) as error:
            self._send_json(HTTPStatus.BAD_REQUEST, {'error': getattr(error, 'code', 'invalid_fields'),
                                                    'message': 'token request could not be completed'})
            return
        self._send_json(HTTPStatus.CREATED if self.command == 'POST' and not token_id else HTTPStatus.OK, result)

    def _read_mcp_management_json(self):
        """Requires an exactly framed small body and duplicate-free JSON."""
        if (self.headers.get('Content-Type','').split(';')[0] != 'application/json'
                or self.headers.get('Transfer-Encoding')
                or len(self.headers.get_all('Content-Length') or []) != 1):
            raise ValueError('invalid framing')
        length = self._parse_content_length()
        if length is None or not 0 < length <= 4096:
            raise ValueError('invalid length')
        self.connection.settimeout(10)
        raw = self.rfile.read(length)
        result = strict_json(raw.decode('utf-8'))
        if len(raw) != length or not isinstance(result, dict):
            raise ValueError('invalid object')
        return result
