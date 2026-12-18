"""Add durable MR testing rounds without rewriting immutable input identities."""


def migrate_v9(connection):
    """Freeze legacy ownership into round one; no lifecycle transition is inferred."""
    connection.execute("PRAGMA foreign_keys=OFF")
    connection.executescript("""
        BEGIN IMMEDIATE;
        ALTER TABLE coverage_cycles ADD COLUMN current_round INTEGER NOT NULL DEFAULT 1;
        ALTER TABLE builds ADD COLUMN round_number INTEGER NOT NULL DEFAULT 1;
        ALTER TABLE runs ADD COLUMN round_number INTEGER NOT NULL DEFAULT 1;
        CREATE TABLE cycle_rounds (
            cycle_id TEXT NOT NULL REFERENCES coverage_cycles(id),
            round_number INTEGER NOT NULL CHECK(round_number > 0),
            task_id TEXT NOT NULL UNIQUE,
            confirmation TEXT NOT NULL,
            lifecycle TEXT NOT NULL CHECK(lifecycle IN ('active','finalizing','archived')),
            revision INTEGER NOT NULL DEFAULT 0,
            head_sha TEXT NOT NULL,
            observed_json TEXT,
            cutoff_json TEXT,
            cutoff_at TEXT,
            archive_id TEXT,
            archived_at TEXT,
            blocked_reason TEXT,
            PRIMARY KEY(cycle_id, round_number)
        );
        INSERT INTO cycle_rounds(cycle_id,round_number,task_id,confirmation,lifecycle,head_sha)
            SELECT id,1,id,lower(hex(randomblob(24))),'active',head_sha FROM coverage_cycles;
        CREATE TRIGGER coverage_cycle_round_insert AFTER INSERT ON coverage_cycles BEGIN
            INSERT INTO cycle_rounds(cycle_id,round_number,task_id,confirmation,lifecycle,head_sha)
            VALUES(NEW.id,1,NEW.id,lower(hex(randomblob(24))),'active',NEW.head_sha);
        END;
        CREATE TABLE round_build_exceptions (
            task_id TEXT NOT NULL REFERENCES cycle_rounds(task_id),
            build_id TEXT NOT NULL,
            manifest_sha256 TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY(task_id,build_id)
        );
        CREATE TABLE retirement_records (
            task_id TEXT PRIMARY KEY REFERENCES cycle_rounds(task_id),
            plan_json TEXT NOT NULL,
            progress_json TEXT NOT NULL
        );
        CREATE TRIGGER builds_round_immutable BEFORE UPDATE OF round_number ON builds
            WHEN OLD.round_number<>NEW.round_number BEGIN SELECT RAISE(ABORT,'round_is_immutable'); END;
        CREATE TRIGGER runs_round_immutable BEFORE UPDATE OF round_number ON runs
            WHEN OLD.round_number<>NEW.round_number BEGIN SELECT RAISE(ABORT,'round_is_immutable'); END;
        CREATE INDEX builds_round ON builds(cycle_id,round_number);
        CREATE INDEX runs_round ON runs(cycle_id,round_number);

    """)
    # Task IDs remain UUIDs, but later rounds are distinct from their owning Cycle.
    existing = connection.execute("SELECT sql FROM sqlite_master WHERE name='cycle_analysis_states'").fetchone()
    if existing is not None:
        import re
        sql = re.sub(r'CREATE TABLE\s+["`\[]?cycle_analysis_states["`\]]?', 'CREATE TABLE cycle_analysis_states_v9', existing[0], count=1, flags=re.I)
        sql = sql.replace("REFERENCES coverage_cycles(id)", "REFERENCES cycle_rounds(task_id)")
        connection.execute(sql)
        connection.execute("INSERT INTO cycle_analysis_states_v9 SELECT * FROM cycle_analysis_states")
        connection.execute("DROP TABLE cycle_analysis_states")
        connection.execute("ALTER TABLE cycle_analysis_states_v9 RENAME TO cycle_analysis_states")
        connection.execute("CREATE INDEX cycle_analysis_states_status_index ON cycle_analysis_states(status,requested_at,cycle_id)")
    connection.execute("CREATE TABLE mr_mark_state_v9 (cycle_id TEXT PRIMARY KEY REFERENCES cycle_rounds(task_id),version TEXT NOT NULL,revision INTEGER NOT NULL)")
    connection.execute("INSERT INTO mr_mark_state_v9 SELECT * FROM mr_mark_state")
    connection.execute("DROP TABLE mr_mark_state")
    connection.execute("ALTER TABLE mr_mark_state_v9 RENAME TO mr_mark_state")
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        import sqlite3
        raise sqlite3.IntegrityError("round migration foreign key check failed")
    connection.execute("PRAGMA user_version=9")
    connection.commit()
    connection.execute("PRAGMA foreign_keys=ON")
