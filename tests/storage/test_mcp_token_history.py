"""Production history-query work must depend on the selected owner's page, not other users."""
import sqlite3
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from ioscoverage.storage.mcp_tokens import MCPTokenStore
from tests.storage import test_accounts as fixtures


class MCPTokenHistoryWorkTests(unittest.TestCase):
    """Counts SQLite VM instructions so a small LIMIT cannot disguise a global scan."""

    def setUp(self):
        """Initializes the production schema and three isolated platform accounts."""
        fixture = fixtures.AccountStoreTests()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        self.database = fixture.database
        self.owner = fixture.store.create_user('history-owner', 'password-value', 'developer')['id']
        self.other = fixture.store.create_user('history-other', 'password-value', 'developer')['id']
        self.empty = fixture.store.create_user('history-empty', 'password-value', 'developer')['id']
        self.store = MCPTokenStore(self.database)

    def add_history(self, user_id, start, count):
        """Seeds revoked synthetic metadata through the production table, with no raw keys."""
        with sqlite3.connect(self.database) as db:
            db.executemany('INSERT INTO mcp_tokens VALUES (?,?,?,?,?,?,?)', (
                (format(n, '064x'), user_id, 'Fixture key', '["mcp_read"]',
                 '2026-01-01T00:00:00+00:00', None, '2026-01-02T00:00:00+00:00')
                for n in range(start, start + count)))

    def measured_page(self, user_id, **kwargs):
        """Instruments the actual query and owner-name join, excluding connection setup."""
        steps = 0
        connect = self.store._database

        def progress():
            nonlocal steps
            steps += 1
            return 0

        @contextmanager
        def measured():
            with connect() as db:
                db.set_progress_handler(progress, 1)
                try:
                    yield db
                finally:
                    db.set_progress_handler(None, 0)

        with patch.object(self.store, '_database', measured):
            result = self.store.list(user_id, **kwargs)
        return result, steps

    def test_small_owner_and_empty_owner_work_ignore_100k_other_users_records(self):
        """First/exhausted-owner pages stay small even when all newer rows belong to others."""
        self.add_history(self.owner, 1, 1)
        expected, baseline = self.measured_page(self.owner, limit=1)
        empty_expected, empty_baseline = self.measured_page(self.empty, limit=1)
        self.add_history(self.other, 1000, 100000)
        actual, populated = self.measured_page(self.owner, limit=1)
        empty_actual, empty_populated = self.measured_page(self.empty, limit=1)
        self.assertEqual(actual, expected)
        self.assertEqual(empty_actual, empty_expected)
        self.assertLessEqual(populated, baseline + 128, (baseline, populated))
        self.assertLessEqual(empty_populated, empty_baseline + 128, (empty_baseline, empty_populated))
        self.assertLess(populated, 512)

    def test_owner_continuation_seeks_past_interleaved_other_user_history(self):
        """Every keyset page, including exhaustion, seeks the selected user's rowid range."""
        self.add_history(self.owner, 1, 1)
        self.add_history(self.other, 1000, 50000)
        self.add_history(self.owner, 2, 1)
        self.add_history(self.other, 51000, 50000)
        self.add_history(self.owner, 3, 1)
        seen = []
        before = None
        for expected in (3, 2, 1):
            (records, next_position), steps = self.measured_page(self.owner, limit=1, before=before)
            self.assertEqual([row['id'] for row in records], [format(expected, '064x')])
            self.assertLess(steps, 512, steps)
            seen.extend(row['id'] for row in records)
            before = next_position
        self.assertIsNone(before)
        self.assertEqual(len(set(seen)), 3)
        (records, position), steps = self.measured_page(self.owner, limit=1, before=1)
        self.assertEqual((records, position), ([], None))
        self.assertLess(steps, 512)
        # The admin page intentionally spans all owners but still follows the global rowid bound.
        (records, position), steps = self.measured_page(self.owner, admin=True, limit=1)
        self.assertEqual(records[0]['id'], format(3, '064x'))
        self.assertIsNotNone(position)
        self.assertLess(steps, 512)
