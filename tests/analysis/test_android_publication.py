"""Disk-full boundaries must preserve old success and already persisted inputs."""

import errno
import sqlite3
from pathlib import Path
import tempfile
import unittest
import uuid
from contextlib import contextmanager
from unittest.mock import patch

from ioscoverage.analysis.android.publication import publish
from ioscoverage.storage.android_evidence import references


class AndroidPublicationFailureTests(unittest.TestCase):
    def test_independent_completion_stays_hidden_while_another_writer_holds_the_database(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "db"
            staging = root / "staging"
            staging.mkdir()
            (staging / "summary.json").write_text("{}")
            cycle, build = str(uuid.uuid4()), str(uuid.uuid4())
            digest = "a" * 64
            destination = root / "android-build" / cycle / build / digest

            @contextmanager
            def immediate_lock(path):
                with sqlite3.connect(path, timeout=0) as connection:
                    connection.execute("BEGIN IMMEDIATE")
                    yield

            with sqlite3.connect(database) as writer:
                writer.execute("BEGIN IMMEDIATE")
                with patch("ioscoverage.analysis.android.publication.sqlite_write_lock", immediate_lock):
                    with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                        publish(staging, destination, "cycle_input_set_sha256", digest,
                                evidence_database=database)
                self.assertEqual(references(root, cycle), [])
            (staging / "complete.json").unlink()
            publish(staging, destination, "cycle_input_set_sha256", digest, evidence_database=database)
            self.assertEqual(references(root, cycle)[0]["input_set_sha256"], digest)

    def test_enospc_before_publication_preserves_old_success_and_raw_input(self):
        """Inject ENOSPC at each pre-rename durability boundary, never fill a disk."""
        for boundary in ("os.fsync", "write", "os.rename"):
            with self.subTest(boundary=boundary), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                raw = root / "payload.exec"
                raw.write_bytes(b"immutable accepted input")
                old = root / "old-success"
                old.mkdir()
                (old / "complete.json").write_bytes(b"previous completion")
                staging = root / "staging"
                staging.mkdir()
                (staging / "summary.json").write_bytes(b"new result")
                destination = root / "new-result"
                with patch("ioscoverage.analysis.android.publication." + boundary,
                           side_effect=OSError(errno.ENOSPC, "injected full disk")):
                    with self.assertRaises(OSError):
                        publish(staging, destination, "cycle_input_set_sha256", "a" * 64)
                self.assertFalse(destination.exists())
                self.assertEqual(raw.read_bytes(), b"immutable accepted input")
                self.assertEqual((old / "complete.json").read_bytes(), b"previous completion")
