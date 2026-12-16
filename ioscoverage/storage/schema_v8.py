"""Add an owner-local history access path without rewriting credentials or cursor positions."""


def migrate_v8(connection):
    """Indexes each user's rows in rowid order and publishes the additive schema version."""
    # An ordinary SQLite index appends rowid after its declared keys. With user_id
    # fixed, this single-column index supports both rowid ordering and range seeks.
    connection.executescript("""
        BEGIN IMMEDIATE;
        CREATE INDEX mcp_tokens_owner_history_index ON mcp_tokens(user_id);
        PRAGMA user_version = 8;
        COMMIT;
    """)
