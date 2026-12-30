"""DatabaseMixin responsibility extracted from the stable storage facade."""

import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import uuid
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO, Dict, Iterator, List, Mapping, Optional, Tuple

from ioscoverage.integrations.xcode_artifacts import ArtifactValidationError
from ioscoverage.integrations.git_repository import GitRepositoryError
from ioscoverage.storage.common import *


@contextmanager
def readonly_database(database_path: Path):
    """Forbid SQL writes while permitting SQLite's WAL coordination sidecars.

    Opening a checkpointed WAL database with mode=ro can fail on macOS when its
    last writer removed -shm. mode=rw does not create a missing database; query_only
    prevents application writes and retains normal snapshot/backup locking.
    """
    with closing(sqlite3.connect(Path(database_path).resolve().as_uri()+'?mode=rw',uri=True)) as connection:
        connection.row_factory=sqlite3.Row
        connection.execute('PRAGMA query_only=ON')
        yield connection


@contextmanager
def sqlite_write_lock(database_path: Path) -> Iterator[None]:
    """Orders a filesystem publication with write transactions on the runtime database."""

    uri = Path(database_path).resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=10)) as connection:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            yield


class DatabaseMixin:
    def _connection(self) -> sqlite3.Connection:
        """Opens one request-confined SQLite connection with safe concurrency settings."""

        connection = sqlite3.connect(str(self.database_path), timeout=10, isolation_level="DEFERRED")
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = FULL")
        return connection
    @contextmanager
    def _database(self) -> Iterator[sqlite3.Connection]:
        """Commits or rolls back one short-lived connection and always closes it."""

        connection = self._connection()
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
