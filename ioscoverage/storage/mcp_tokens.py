"""User credential lifecycle with hashes only and transaction-confined connections."""

import hashlib
import json
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from ioscoverage.storage.accounts import AccountStoreError

SCOPES = frozenset(('mcp_read', 'mcp_line_mark'))


class MCPTokenStore:
    """Owns bounded user tokens; active account status is checked on every resolution."""

    def __init__(self, database_path, clock=None):
        """Binds an initialized v8 database without migrating from a request."""
        self.database_path = database_path
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    @contextmanager
    def _database(self):
        """Commits one short transaction and never shares connections across requests."""
        connection = sqlite3.connect(str(self.database_path), timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys=ON')
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def create(self, user_id, label, scopes, expires_at=None):
        """Creates a secret once, after rechecking the owner's active status under lock."""
        now = self.clock().astimezone(timezone.utc)
        if (not isinstance(label, str) or not label.strip() or len(label) > 100
                or any(ord(c) < 32 for c in label) or not isinstance(scopes, list)
                or any(not isinstance(x, str) for x in scopes)
                or len(scopes) != len(set(scopes)) or not set(scopes) <= SCOPES
                or 'mcp_read' not in scopes):
            raise AccountStoreError('invalid_fields', 'label or scopes are invalid')
        if expires_at is not None:
            try:
                expiry = datetime.fromisoformat(expires_at)
                if expiry.tzinfo is None or expiry <= now:
                    raise ValueError()
                expires_at = expiry.astimezone(timezone.utc).isoformat()
            except (TypeError, ValueError):
                raise AccountStoreError('invalid_fields', 'expires_at must be a future timezone-aware time')
        token = 'cch_mcp_' + secrets.token_urlsafe(32)
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self._database() as db:
            db.execute('BEGIN IMMEDIATE')
            user = db.execute('SELECT status FROM platform_users WHERE id=?', (user_id,)).fetchone()
            if user is None or user['status'] != 'active':
                raise AccountStoreError('account_disabled', 'an active account is required')
            if db.execute('SELECT COUNT(*) FROM mcp_tokens WHERE user_id=? AND revoked_at IS NULL AND '
                          '(expires_at IS NULL OR expires_at>?)', (user_id, now.isoformat())).fetchone()[0] >= 50:
                raise AccountStoreError('token_limit_reached', 'revoke an existing token first')
            db.execute('INSERT INTO mcp_tokens VALUES (?,?,?,?,?,?,NULL)',
                       (digest, user_id, label.strip(), json.dumps(sorted(scopes)), now.isoformat(), expires_at))
        return {'token': token, 'id': digest, 'label': label.strip(), 'scopes': sorted(scopes),
                'expires_at': expires_at}

    def resolve(self, token):
        """Resolves a nonrevoked, unexpired credential and live account in one read."""
        if not isinstance(token, str) or not token.startswith('cch_mcp_') or len(token) > 256:
            return None
        digest = hashlib.sha256(token.encode()).hexdigest()
        with self._database() as db:
            row = db.execute('SELECT u.id, u.username, u.role, t.scopes_json, t.token_sha256 '
                             'FROM mcp_tokens t JOIN platform_users u ON u.id=t.user_id '
                             "WHERE t.token_sha256=? AND t.revoked_at IS NULL AND u.status='active' "
                             'AND (t.expires_at IS NULL OR t.expires_at>?)',
                             (digest, self.clock().astimezone(timezone.utc).isoformat())).fetchone()
        if row is None:
            return None
        return {**dict(row), 'scopes': frozenset(json.loads(row['scopes_json']))}

    def list(self, user_id, admin=False, limit=50, before=None):
        """Pages insertion order; revoked/expired audit history is preserved.

        The v8 owner-only index has SQLite's implicit rowid suffix: equality on
        user_id followed by a rowid bound yields only this owner's ordered rows.
        Admin all-user pages use the table's global rowid order. Both paths keep
        existing signed cursor positions and avoid a full-history sort.
        """
        if type(limit) is not int or not 1 <= limit <= 100 or (
                before is not None and (type(before) is not int or not 0 < before < 2**63)):
            raise AccountStoreError('invalid_fields', 'token page is invalid')
        where = []
        arguments = []
        if not admin:
            where.append('t.user_id=?')
            arguments.append(user_id)
        if before is not None:
            where.append('t.rowid<?')
            arguments.append(before)
        access = 'NOT INDEXED' if admin else 'INDEXED BY mcp_tokens_owner_history_index'
        with self._database() as db:
            rows = db.execute(
                'SELECT t.rowid AS position,t.token_sha256 AS id,t.user_id,t.label,t.scopes_json,'
                't.created_at,t.expires_at,t.revoked_at,u.username FROM mcp_tokens t ' + access + ' '
                'JOIN platform_users u ON u.id=t.user_id ' +
                ('WHERE ' + ' AND '.join(where) if where else '') +
                ' ORDER BY t.rowid DESC LIMIT ?', (*arguments,limit+1)).fetchall()
        selected = rows[:limit]
        tokens = [{**{k: row[k] for k in row.keys() if k not in ('scopes_json','position')},
                   'scopes': json.loads(row['scopes_json'])} for row in selected]
        return tokens, selected[-1]['position'] if len(rows)>limit else None

    def revoke(self, token_id, user_id, admin=False):
        """Revokes only an owned credential unless the caller is a Web administrator."""
        with self._database() as db:
            cursor = db.execute('UPDATE mcp_tokens SET revoked_at=COALESCE(revoked_at,?) '
                                'WHERE token_sha256=?' + ('' if admin else ' AND user_id=?'),
                                (self.clock().isoformat(), token_id) + (() if admin else (user_id,)))
            if not cursor.rowcount:
                raise AccountStoreError('token_not_found', 'token was not found')
