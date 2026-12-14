"""ArtifactFileMixin responsibility extracted from the stable storage facade."""

import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import stat
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO, Dict, Iterator, List, Mapping, Optional, Tuple

from ioscoverage.integrations.xcode_artifacts import ArtifactValidationError
from ioscoverage.integrations.git_repository import GitRepositoryError
from ioscoverage.storage.common import *


class ArtifactFileMixin:
    def _write_verified_stream(
        self,
        source: BinaryIO,
        destination: Path,
        expected_sha256: str,
        expected_size: Optional[int],
        maximum_bytes: int,
    ) -> int:
        """Streams one upload to a private path, fsyncs, and verifies size and SHA-256."""

        with destination.open("xb") as output:
            total, actual_sha256 = self._stream_and_hash(source, output, maximum_bytes)
            output.flush()
            os.fsync(output.fileno())
        self._validate_stream_result(total, actual_sha256, expected_sha256, expected_size)
        return total
    def _verify_stream(
        self,
        source: BinaryIO,
        expected_sha256: str,
        expected_size: Optional[int],
        maximum_bytes: int,
    ) -> int:
        """Consumes a replayed upload and proves its actual bytes still match the declaration."""

        total, actual_sha256 = self._stream_and_hash(source, None, maximum_bytes)
        self._validate_stream_result(total, actual_sha256, expected_sha256, expected_size)
        return total
    def _stream_and_hash(
        self, source: BinaryIO, output: Optional[BinaryIO], maximum_bytes: int
    ) -> Tuple[int, str]:
        """Reads a bounded stream once, optionally copying it while computing SHA-256."""

        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = source.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > maximum_bytes:
                raise CoverageStoreError("file_too_large", "uploaded file exceeds its configured limit")
            if output is not None:
                output.write(chunk)
            digest.update(chunk)
        return total, digest.hexdigest()
    def _validate_stream_result(
        self,
        total: int,
        actual_sha256: str,
        expected_sha256: str,
        expected_size: Optional[int],
    ) -> None:
        """Applies common non-empty, size, and checksum requirements to streamed bytes."""

        if total <= 0:
            raise CoverageStoreError("empty_file", "uploaded file must not be empty")
        if expected_size is not None and total != expected_size:
            raise CoverageStoreError("size_mismatch", "uploaded file size does not match manifest")
        if not secrets.compare_digest(actual_sha256, expected_sha256):
            raise CoverageStoreError("sha256_mismatch", "uploaded file SHA-256 does not match declaration")
    def _write_bytes(self, destination: Path, payload: bytes) -> None:
        """Writes and fsyncs one staging metadata file before directory publication."""

        with destination.open("xb") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
    def _make_staging_directory(self, kind: str) -> Path:
        """Creates a server-owned staging directory beneath the configured data root."""

        staging_root = self.data_dir / ".staging"
        staging_root.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix="." + kind + "-", dir=str(staging_root)))
    def _build_directory(self, cycle_id: str, build_id: str) -> Path:
        """Returns the server-generated final Build directory."""

        return self.data_dir / "cycles" / cycle_id / "builds" / build_id
    def _run_directory(self, cycle_id: str, run_id: str) -> Path:
        """Returns the server-generated final Run directory independent of Build readiness."""

        return self.data_dir / "cycles" / cycle_id / "runs" / run_id
    def _fsync_directory(self, directory: Path) -> None:
        """Flushes a directory entry after an atomic rename on macOS."""

        descriptor = os.open(str(directory), os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    def _publish_input(self, staging: Path, final: Path) -> bool:
        """Publishes once or resumes an exact orphan under the store mutation guard."""

        parent = self.data_dir
        for part in final.parent.relative_to(parent).parts:
            parent = parent / part
            if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
                raise CoverageStoreError("storage_conflict", "interrupted input path is unsafe")
            parent.mkdir(exist_ok=True)

        if final.exists() or final.is_symlink():
            if final.is_symlink() or not final.is_dir():
                raise CoverageStoreError("storage_conflict", "interrupted input path is unsafe")
            expected = {str(p.relative_to(staging)) for p in staging.rglob("*")}
            actual = {str(p.relative_to(final)) for p in final.rglob("*")}
            if expected != actual:
                raise CoverageStoreError("storage_conflict", "interrupted input has different content")
            for relative in expected:
                old, new = final / relative, staging / relative
                if old.is_symlink() or old.is_dir() != new.is_dir():
                    raise CoverageStoreError("storage_conflict", "interrupted input path is unsafe")
                if new.is_file():
                    with new.open("rb") as stream:
                        size, digest = self._stream_and_hash(stream, None, new.stat().st_size)
                    self._verify_persisted_file(old, size, digest, "storage_conflict")
            for directory in sorted((p for p in final.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
                self._fsync_directory(directory)
            recovered = True
        else:
            self._fsync_directory(staging)
            os.rename(str(staging), str(final))
            recovered = False
        # Newly created ancestry must be durable too, before SQLite can commit.
        current = final
        while current != self.data_dir:
            self._fsync_directory(current)
            current = current.parent
        self._fsync_directory(self.data_dir)
        return recovered

    def _verify_persisted_file(self, path: Path, size: int, digest: str, code="stored_file_corrupt") -> None:
        """Checks immutable bytes without following links and re-fsyncs recovery input."""

        try:
            descriptor = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(descriptor, "rb") as stream:
                status = os.fstat(stream.fileno())
                if not stat.S_ISREG(status.st_mode) or status.st_size != size:
                    raise CoverageStoreError(code, "stored input differs from its immutable identity")
                actual_size, actual_sha = self._stream_and_hash(stream, None, size)
                if actual_size != size or actual_sha != digest:
                    raise CoverageStoreError(code, "stored input differs from its immutable identity")
                os.fsync(stream.fileno())
        except OSError as error:
            raise CoverageStoreError(code, "stored input is missing or unsafe") from error
