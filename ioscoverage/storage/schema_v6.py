"""Additive storage for Cycle MR line marks and ordered observations."""


def migrate_v6(connection):
    """Creates the annotation tables without rewriting coverage data."""

    connection.executescript("""
        BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS mr_mark_state (
            cycle_id TEXT PRIMARY KEY REFERENCES coverage_cycles(id) ON DELETE CASCADE,
            version TEXT NOT NULL,
            revision INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS mr_mark_observations (
            cycle_id TEXT NOT NULL REFERENCES mr_mark_state(cycle_id) ON DELETE CASCADE,
            version TEXT NOT NULL,
            head_sha TEXT NOT NULL,
            PRIMARY KEY (cycle_id, version)
        );
        CREATE TABLE IF NOT EXISTS mr_line_marks (
            id TEXT PRIMARY KEY,
            cycle_id TEXT NOT NULL REFERENCES mr_mark_state(cycle_id) ON DELETE CASCADE,
            original_version TEXT NOT NULL,
            original_head TEXT NOT NULL,
            original_path TEXT NOT NULL,
            original_line INTEGER NOT NULL CHECK(original_line > 0),
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            creation_presentation TEXT NOT NULL,
            creation_evidence TEXT NOT NULL,
            version TEXT NOT NULL,
            head_sha TEXT NOT NULL,
            path TEXT NOT NULL,
            line INTEGER NOT NULL CHECK(line > 0),
            status TEXT NOT NULL CHECK(status IN ('active', 'invalidated', 'revoked', 'superseded')),
            ended_by TEXT,
            ended_at TEXT
        );
        CREATE INDEX IF NOT EXISTS mr_line_marks_active
            ON mr_line_marks(cycle_id, version, path, line) WHERE status = 'active';
        CREATE INDEX IF NOT EXISTS mr_line_marks_origin
            ON mr_line_marks(cycle_id, original_version, original_path, original_line);
        PRAGMA user_version = 6;
        COMMIT;
    """)
