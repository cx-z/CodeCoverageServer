"""The owner-history index migration preserves credentials, rowid cursors and all domain rows."""
import sqlite3
import unittest

from ioscoverage.storage.coverage_store import CoverageStore
from ioscoverage.storage.mcp_tokens import MCPTokenStore
from ioscoverage.storage.schema_v8 import migrate_v8
from tests.helpers import project_registry
from tests.storage import test_accounts as fixtures


class SchemaV8MigrationTests(unittest.TestCase):
    def setUp(self):
        """Creates a real initialized runtime, then models its pre-index v7 state."""
        fixture = fixtures.AccountStoreTests()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        self.fixture = fixture
        self.user = fixture.store.create_user('migration-owner', 'password-value', 'developer')['id']
        self.tokens = MCPTokenStore(fixture.database)
        self.active = self.tokens.create(self.user, 'Active', ['mcp_read'])
        revoked = self.tokens.create(self.user, 'Revoked', ['mcp_read'])
        self.tokens.revoke(revoked['id'], self.user)
        with sqlite3.connect(fixture.database) as db:
            from tests.round_schema_fixture import remove_round_schema
            remove_round_schema(db)
            db.execute('DROP INDEX mcp_tokens_owner_history_index')
            db.execute('PRAGMA user_version=7')

    def snapshot(self):
        """Captures row bytes and cursor coordinates without exposing any credentials."""
        with sqlite3.connect(self.fixture.database) as db:
            tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            return {table: db.execute('SELECT rowid,'+','.join(row[1] for row in db.execute('PRAGMA table_info('+table+')') if row[1] not in ('current_round','round_number'))+' FROM '+table+' ORDER BY rowid').fetchall()
                    for table in tables if table not in ('cycle_rounds','round_build_exceptions','retirement_records')}

    def upgrade(self):
        """Uses production initialization rather than calling a migration behind the facade."""
        return CoverageStore(self.fixture.database, self.fixture.root/'data',
            project_registry(self.fixture.root/'ExampleApp'),
            object())

    def test_v7_upgrade_is_additive_idempotent_and_preserves_old_cursor_positions(self):
        before = self.snapshot()
        # The old signed cursor contains a rowid; its coordinate must survive index creation.
        with sqlite3.connect(self.fixture.database) as db:
            old_position = db.execute('SELECT MAX(rowid) FROM mcp_tokens').fetchone()[0]
        self.upgrade()
        self.upgrade()
        self.assertEqual(self.snapshot(), before)
        records, cursor = self.tokens.list(self.user, limit=1, before=old_position)
        self.assertEqual([row['id'] for row in records], [self.active['id']])
        self.assertIsNone(cursor)
        self.assertEqual(self.tokens.resolve(self.active['token'])['id'], self.user)
        with sqlite3.connect(self.fixture.database) as db:
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 9)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
            self.assertIsNotNone(db.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name='mcp_tokens_owner_history_index'").fetchone())

    def test_failed_version_publication_rolls_back_the_index_and_leaves_v7_usable(self):
        before = self.snapshot()
        with sqlite3.connect(self.fixture.database) as db:
            def authorize(action, first, second, database, trigger):
                if action == sqlite3.SQLITE_PRAGMA and first == 'user_version' and second == '8':
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            db.set_authorizer(authorize)
            with self.assertRaises(sqlite3.DatabaseError):
                with db:
                    migrate_v8(db)
            db.set_authorizer(lambda *args: sqlite3.SQLITE_OK)
            self.assertEqual(db.execute('PRAGMA user_version').fetchone()[0], 7)
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_master WHERE name='mcp_tokens_owner_history_index'").fetchone())
        self.assertEqual(self.snapshot(), before)
        self.assertIsNotNone(self.tokens.resolve(self.active['token']))
