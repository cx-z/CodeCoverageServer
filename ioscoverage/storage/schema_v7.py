"""Additive user MCP credentials; existing coverage evidence is untouched."""


def migrate_v7(connection):
    """Publishes token storage and schema version in one SQLite transaction."""
    connection.executescript("""
        BEGIN IMMEDIATE;
        CREATE TABLE mcp_tokens (
            token_sha256 TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES platform_users(id),
            label TEXT NOT NULL,
            scopes_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            expires_at TEXT,
            revoked_at TEXT
        );
        CREATE INDEX mcp_tokens_user_index ON mcp_tokens(user_id, revoked_at, expires_at);
        PRAGMA user_version = 7;
        COMMIT;
    """)
