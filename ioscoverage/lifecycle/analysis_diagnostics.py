"""Lifecycle of private Android attempts owned by the analysis process boundary."""

import json
import logging
import os
import re
import stat
import threading
import time
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path

ATTEMPT_ENV = "IOS_COVERAGE_ANDROID_ATTEMPT"
RETENTION_SECONDS = 72 * 60 * 60
_CYCLE_ID = r"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})"
_WORKSPACE = re.compile(r"android-attempt-" + _CYCLE_ID + r"-([0-9a-f]{32})")
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_LOG = logging.getLogger("ios_coverage_server")


@contextmanager
def _directory(name, *, parent=None):
    """Opens and pins a single directory entry without following links."""
    fd = os.open(name, _DIRECTORY, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _analysis_root(path):
    with _directory(path.parent) as runtime, _directory(path.name, parent=runtime) as analysis:
        yield analysis


def workspace(analysis_root: Path, cycle_id: str, attempt_id: str) -> Path:
    """Derives a path below the configured, physical analysis directory."""
    name = f"android-attempt-{cycle_id}-{attempt_id}"
    if not _WORKSPACE.fullmatch(name):
        raise ValueError("invalid Android diagnostic workspace")
    try:
        with _analysis_root(analysis_root) as analysis, _directory(".staging", parent=analysis):
            pass
    except FileNotFoundError:
        pass
    return analysis_root / ".staging" / name


def _deadline(name, attempt):
    """Accepts only an exact attempt owner and its durable failure record."""
    match = _WORKSPACE.fullmatch(name)
    if match is None:
        raise ValueError("invalid diagnostic owner")
    fd = os.open("failure.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=attempt)
    with os.fdopen(fd, "rb") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError("invalid diagnostic record")
        raw = source.read(4097)
    if len(raw) > 4096:
        raise ValueError("diagnostic record exceeds its size limit")
    failure = json.loads(raw)
    if (type(failure["schema_version"]) is not int or failure["schema_version"] != 1
            or failure["status"] != "failed"
            or (failure["cycle_id"], failure["attempt_id"]) != match.groups()):
        raise ValueError("invalid diagnostic owner")
    failed_at = datetime.fromisoformat(failure["failed_at"])
    if failed_at.utcoffset() is None:
        raise ValueError("missing diagnostic time zone")
    return failed_at.timestamp() + RETENTION_SECONDS


def _archive(analysis, staging, name, *, stage, code, message, failed_at=None, recorded_only=False):
    match = _WORKSPACE.fullmatch(name)
    if match is None:
        raise ValueError("invalid diagnostic workspace")
    with _directory(name, parent=staging) as attempt:
        try:
            _deadline(name, attempt)
        except FileNotFoundError:
            if recorded_only:
                return
            try:
                with _directory("attachments", parent=attempt) as attachments:
                    nonempty = bool(os.listdir(attachments))
                if not nonempty:
                    os.rmdir("attachments", dir_fd=attempt)
            except FileNotFoundError:
                nonempty = False
            try:
                os.unlink(".failure-pending", dir_fd=attempt)
            except FileNotFoundError:
                pass
            if not nonempty:
                os.rmdir(name, dir_fd=staging)
                return
            failure = dict(schema_version=1, status="failed", cycle_id=match[1], attempt_id=match[2],
                           failure_stage=stage, error=code, message=message,
                           failed_at=failed_at if failed_at is not None else datetime.now(timezone.utc).isoformat())
            fd = os.open(".failure-pending", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         0o600, dir_fd=attempt)
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                json.dump(failure, output)
                output.flush()
                os.fsync(output.fileno())
            os.replace(".failure-pending", "failure.json", src_dir_fd=attempt, dst_dir_fd=attempt)
        # A visible record must be durable before publishing its directory, also on retry.
        os.fsync(attempt)
        try:
            os.mkdir(".failed", mode=0o700, dir_fd=analysis)
        except FileExistsError:
            pass
        with _directory(".failed", parent=analysis) as failed:
            try:
                os.stat(name, dir_fd=failed, follow_symlinks=False)
            except FileNotFoundError:
                os.rename(name, name, src_dir_fd=staging, dst_dir_fd=failed)
            else:
                raise ValueError("diagnostic archive already exists")
            os.fsync(failed)
            os.fsync(staging)
            os.fsync(analysis)


def finish_attempt(directory: Path, *, stage: str, code: str, message: str, failed_at=None) -> None:
    """Archives a stopped owner's workspace beneath pinned analysis directories."""
    if directory.parent.name != ".staging":
        raise ValueError("invalid diagnostic staging directory")
    try:
        with _analysis_root(directory.parent.parent) as analysis, _directory(".staging", parent=analysis) as staging:
            _archive(analysis, staging, directory.name, stage=stage, code=code, message=message, failed_at=failed_at)
    except FileNotFoundError:
        # An attempt can end without allocating staging, or another sweep can relocate it.
        return


def recover_stopped_attempts(analysis_root: Path, *, recorded_only=False) -> None:
    """Recover under the runtime lease, or retry only already recorded failures online."""
    try:
        with _analysis_root(analysis_root) as analysis, _directory(".staging", parent=analysis) as staging:
            for name in os.listdir(staging):
                if not _WORKSPACE.fullmatch(name):
                    continue
                try:
                    _archive(analysis, staging, name, stage="orchestration", code="analysis_interrupted",
                             message="Android analysis was interrupted", recorded_only=recorded_only)
                except (OSError, ValueError, KeyError, TypeError):
                    _LOG.warning("Android diagnostic workspace could not be archived")
    except FileNotFoundError:
        return


def unresolved_staging(analysis_root: Path) -> bool:
    """A durable failure record proves the worker released this staging entry."""
    try:
        with _analysis_root(analysis_root) as analysis, _directory(".staging", parent=analysis) as staging:
            for name in os.listdir(staging):
                try:
                    with _directory(name, parent=staging) as attempt:
                        _deadline(name, attempt)
                except (OSError, ValueError, KeyError, TypeError):
                    return True
    except FileNotFoundError:
        return False
    return False


def managed_failed_inputs(analysis_root: Path, cycle_id: str, now: float):
    """Yields live dependencies in archived and pending-relocation diagnostic trees."""
    with _analysis_root(analysis_root) as analysis:
        for area in (".failed", ".staging"):
            try:
                with _directory(area, parent=analysis) as parent:
                    for name in sorted(os.listdir(parent)):
                        match = _WORKSPACE.fullmatch(name)
                        if match is None or match[1] != cycle_id:
                            continue
                        with _directory(name, parent=parent) as attempt:
                            try:
                                deadline = _deadline(name, attempt)
                            except FileNotFoundError:
                                if area == ".staging":
                                    continue  # Still governed by the unresolved-work barrier.
                                raise
                            if now >= deadline:
                                continue
                            attachments = analysis_root / area / name / "attachments"
                            if not attachments.is_symlink():
                                for staged in sorted(attachments.glob("android-*")):
                                    inputs = staged / "inputs.json"
                                    if not staged.is_symlink() and inputs.is_file() and not inputs.is_symlink():
                                        yield inputs
            except FileNotFoundError:
                if (analysis_root / area).exists():
                    raise


def _remove_tree(parent, name):
    """Removes the owned tree using directory descriptors throughout traversal."""
    with _directory(name, parent=parent) as directory:
        for entry in os.listdir(directory):
            info = os.stat(entry, dir_fd=directory, follow_symlinks=False)
            if stat.S_ISDIR(info.st_mode):
                _remove_tree(directory, entry)
            else:
                os.unlink(entry, dir_fd=directory)
        os.fsync(directory)
        current = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if not os.path.samestat(current, os.fstat(directory)):
            raise ValueError("diagnostic directory changed during expiry")
        os.rmdir(name, dir_fd=parent)


class AnalysisDiagnosticRetention:
    """Expires closed attachments without pausing the scheduler."""

    def __init__(self, analysis_root: Path, *, clock=time.time, mutation_guard=nullcontext):
        self._mutation_guard=mutation_guard
        self.analysis_root = analysis_root
        self.clock = clock
        self._pending = {}
        self._pending_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="analysis-diagnostic-retention")

    def finish_attempt(self, directory: Path, *, stage: str, code: str, message: str) -> None:
        """Archives a parent-confirmed stop and retains its record on I/O errors."""
        if directory.parent != self.analysis_root / ".staging":
            raise ValueError("invalid diagnostic staging directory")
        failure = dict(stage=stage, code=code, message=message,
                       failed_at=datetime.fromtimestamp(self.clock(), timezone.utc).isoformat())
        try:
            finish_attempt(directory, **failure)
        except OSError:
            with self._pending_lock:
                self._pending.setdefault(directory, failure)
            raise

    def _retry_pending(self) -> None:
        """Retries the exact stopped workspaces with their first failure timestamps."""
        with self._pending_lock:
            pending = tuple(self._pending.items())
        for directory, failure in pending:
            try:
                finish_attempt(directory, **failure)
            except OSError:
                _LOG.warning("Android diagnostic workspace still awaits archival")
                continue
            except (ValueError, KeyError, TypeError):
                _LOG.warning("Android diagnostic workspace failed ownership validation")
            with self._pending_lock:
                self._pending.pop(directory, None)

    def maintain(self) -> float:
        """Retries parent-owned work, relocates recorded work and then expires attachments."""
        with self._mutation_guard():
            self._retry_pending()
            recover_stopped_attempts(self.analysis_root, recorded_only=True)
            return self.expire()

    def start(self) -> None:
        self._thread.start()

    def shutdown(self) -> None:
        self._stop.set()
        if self._thread.ident is not None:
            self._thread.join()
        self._retry_pending()

    def expire(self) -> float:
        now = self.clock()
        next_due = now + 60
        try:
            with _analysis_root(self.analysis_root) as analysis, _directory(".failed", parent=analysis) as failed:
                for name in os.listdir(failed):
                    if not _WORKSPACE.fullmatch(name):
                        continue
                    try:
                        with _directory(name, parent=failed) as attempt:
                            due = _deadline(name, attempt)
                            if now < due:
                                next_due = min(next_due, due)
                            else:
                                try:
                                    _remove_tree(attempt, "attachments")
                                except FileNotFoundError:
                                    pass
                                os.fsync(attempt)
                    except (OSError, ValueError, KeyError, TypeError):
                        _LOG.warning("Android diagnostic attachments could not be expired")
        except FileNotFoundError:
            pass
        return next_due

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                due = self.maintain()
            except OSError:
                _LOG.warning("Android diagnostic retention could not scan the archive")
                due = self.clock() + 60
            self._stop.wait(max(0, due - self.clock()))
