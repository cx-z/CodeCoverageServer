"""Content-verified, append-only MR line facts anchored to fixed Git source."""

import hashlib
import json
import logging
import os
import re
import tempfile
from contextlib import nullcontext
from pathlib import PurePosixPath
from stat import S_ISREG
from uuid import UUID

from ioscoverage.integrations.git_repository import GIT_SHA_PATTERN
from ioscoverage.storage.database import sqlite_write_lock

POLICY = "mr-line-state/1"
LLVM_POLICY = "mr-line-state/2"
FACTS = frozenset(("covered", "partial", "measured", "excluded"))
LLVM_FACTS = FACTS | {"llvm_partial", "llvm_zero"}
DIGEST = re.compile(r"[0-9a-f]{64}")
MAX_BYTES = 16 * 1024 * 1024


class _BatchRejected(ValueError):
    """Carries a bounded diagnostic reason without local paths or payloads."""


def source_digest(source):
    return hashlib.sha256(source.encode()).hexdigest()


class MRLineState:
    """One projection's immutable inputs and pending facts, confined to its cold owner."""

    def __init__(self, analysis_root, project, cycle_id, engine, round_number=1):
        if str(UUID(cycle_id)) != cycle_id or engine not in ("llvm", "jacoco"):
            raise ValueError("invalid MR line state identity")
        self.root = analysis_root / "mr-line-state"
        self.directory = self.root / cycle_id
        if round_number > 1:
            self.directory = self.directory / ("round-"+str(round_number))
        self.identity = {"policy": POLICY, "project": project, "cycle_id": cycle_id, "engine": engine}
        self.references = self.discover()
        self.known = {}
        self.pending = {}
        self.retryable = False

    def discover(self):
        if self.root.is_symlink() or self.directory.is_symlink():
            raise ValueError("unsafe MR line state directory")
        try:
            return tuple(sorted(path.stem for path in self.directory.iterdir()
                                if path.suffix == ".json" and DIGEST.fullmatch(path.stem)))
        except FileNotFoundError:
            return ()

    def load(self):
        """Reject a bad batch as a unit. Keep a single diagnostic per failure reason."""
        reported = set()
        for digest in self.references:
            try:
                entries = self._load_batch(digest)
            except (OSError, ValueError, TypeError, KeyError) as error:
                if isinstance(error, _BatchRejected):
                    reason = str(error)
                else:
                    reason = "io" if isinstance(error, OSError) else "invalid_format"
                if reason != "unsupported_policy":
                    self.retryable = True
                if reason not in reported:
                    reported.add(reason)
                    logging.getLogger(__name__).warning(
                        "mr_line_state_batch_rejected reason=%s digest=%s", reason, digest)
                continue
            for anchor, rows in entries:
                self.known.setdefault(anchor, set()).update(rows)
        return self.known

    def _load_batch(self, digest):
        path = self.directory / (digest + ".json")
        metadata = path.lstat()
        if not S_ISREG(metadata.st_mode) or metadata.st_size > MAX_BYTES:
            raise _BatchRejected("invalid_file")
        with path.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise _BatchRejected("invalid_file")
        if hashlib.sha256(raw).hexdigest() != digest:
            raise _BatchRejected("checksum")
        document = json.loads(raw)
        identity = document["identity"]
        if not isinstance(identity, dict) or not isinstance(identity["policy"], str):
            raise _BatchRejected("invalid_format")
        policy = identity["policy"]
        llvm = self.identity["engine"] == "llvm" and policy == LLVM_POLICY
        if policy != POLICY and not llvm:
            raise _BatchRejected("unsupported_policy")
        if identity != {**self.identity, "policy": policy}:
            raise _BatchRejected("identity")
        allowed_facts = LLVM_FACTS if llvm else FACTS
        entries = [(tuple(entry["anchor"]), set(map(tuple, entry["rows"])))
                   for entry in document["files"]]
        for anchor, rows in entries:
            sha, path, source_sha, scope, root, module = anchor
            if (not GIT_SHA_PATTERN.fullmatch(sha) or not DIGEST.fullmatch(source_sha)
                    or not path or path != PurePosixPath(path).as_posix()
                    or PurePosixPath(path).is_absolute() or ".." in PurePosixPath(path).parts
                    or any(char in path for char in "\x00\n\r\t\\")
                    or not all(isinstance(value, str) for value in (scope, root, module))
                    or any(type(line) is not int or line < 1 or fact not in allowed_facts for line, fact in rows)):
                raise _BatchRejected("invalid_format")
        return entries

    def record(self, anchor, number, fact):
        """Deduplicate immutable facts at their verified source, even across MR heads."""
        row = number, fact
        if row not in self.known.get(anchor, ()):
            self.pending.setdefault(anchor, set()).add(row)

    def publish(self, *, database_path=None):
        """Publish one fsynced completion. A late writer can only add facts."""
        if not self.pending:
            return ()
        files = [{"anchor": anchor, "rows": sorted(rows)}
                 for anchor, rows in sorted(self.pending.items())]
        policy = LLVM_POLICY if any(fact not in FACTS for rows in self.pending.values()
                                    for _, fact in rows) else POLICY
        raw = json.dumps({"identity": {**self.identity, "policy": policy}, "files": files},
                         sort_keys=True, separators=(",", ":")).encode()
        if len(raw) > MAX_BYTES:
            raise ValueError("MR line state batch exceeds size limit")
        digest = hashlib.sha256(raw).hexdigest()
        destination = self.directory / (digest + ".json")
        self.directory.mkdir(parents=True, exist_ok=True)
        if self.root.is_symlink() or self.directory.is_symlink() or destination.is_symlink():
            raise ValueError("unsafe MR line state publication")
        descriptor, temporary = tempfile.mkstemp(prefix=".mr-lines-", dir=self.directory)
        try:
            with os.fdopen(descriptor, "wb") as output:
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
            # Durably create the directory chain before making a batch visible.
            for parent in (self.root, self.root.parent):
                self._sync_directory(parent)
            with sqlite_write_lock(database_path) if database_path is not None else nullcontext():
                had_entry = destination.exists()
                os.replace(temporary, destination)
                try:
                    self._sync_directory(self.directory)
                except OSError:
                    # Keep the failed new batch out of subsequent discovery so the
                    # next cold computation can regenerate and durably publish it.
                    if not had_entry:
                        destination.unlink()
                    raise
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return (digest,)


    @staticmethod
    def _sync_directory(path):
        descriptor = os.open(path, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
