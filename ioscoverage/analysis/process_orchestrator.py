#!/usr/bin/env python3
"""Process-isolated production boundary for one Cycle orchestration attempt."""

import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Callable, Mapping, Optional, Sequence

from ioscoverage.memory.events import clean_environment, execution_metadata, TOKEN_ENV
from ioscoverage.analysis.orchestrator import (
    CycleAnalysisOrchestrationError,
    CycleAnalysisOrchestrationResult,
)
from ioscoverage.lifecycle.analysis_diagnostics import ATTEMPT_ENV, finish_attempt, workspace
from ioscoverage.lifecycle.runtime_lock import RUNTIME_LOCK_LEASE_FD_ENV
from ioscoverage.platforms import IMPLEMENTED_PLATFORMS, validated_platforms
from ioscoverage.source_paths import REPOSITORY_ROOT


MAX_WORKER_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_REGISTRY_SNAPSHOT_BYTES = 1024 * 1024
TERMINATE_GRACE_SECONDS = 2.0
KILL_GRACE_SECONDS = 2.0


class ProcessCycleAnalysisOrchestrator:
    """Runs the existing orchestrator in one terminable child process group."""

    def __init__(
        self,
        runtime_root: Path,
        project_registry_document: Mapping[str, object],
        developer_dir: Optional[Path],
        command_factory: Optional[Callable[[str], Sequence[str]]] = None,
        terminate_grace_seconds: float = TERMINATE_GRACE_SECONDS,
        kill_grace_seconds: float = KILL_GRACE_SECONDS,
        runtime_lock_descriptor: Optional[int] = None,
        diagnostic_finisher: Callable[..., None] = finish_attempt,
        enabled_platforms=IMPLEMENTED_PLATFORMS,
        memory_monitor=None,
        memory_metadata=None,
    ):
        """Captures trusted startup configuration and an optional test command boundary."""

        self.memory_monitor = memory_monitor
        self.memory_metadata = memory_metadata
        self._memory_unconfirmed_attempt = None
        self.runtime_root = runtime_root.resolve()
        self.project_registry_json = json.dumps(
            project_registry_document, sort_keys=True, separators=(",", ":")
        )
        if len(self.project_registry_json.encode("utf-8")) > MAX_REGISTRY_SNAPSHOT_BYTES:
            raise ValueError("project registry snapshot is too large")
        self.enabled_platforms = validated_platforms(enabled_platforms)
        self.developer_dir = developer_dir.resolve() if developer_dir is not None and "ios" in self.enabled_platforms else None
        self.command_factory = command_factory or self._worker_command
        self.terminate_grace_seconds = max(0.0, terminate_grace_seconds)
        self.kill_grace_seconds = max(0.0, kill_grace_seconds)
        if runtime_lock_descriptor is not None:
            try:
                os.fstat(runtime_lock_descriptor)
            except OSError as error:
                raise ValueError("runtime lock descriptor is invalid") from error
        self.runtime_lock_descriptor = runtime_lock_descriptor
        self._diagnostic_finisher = diagnostic_finisher
        self._lock = threading.Lock()
        self._active: Optional[subprocess.Popen] = None
        self._unconfirmed_attempt: Optional[Path] = None
        self._stopping = False

    def analyze(self, cycle_id: str, round_number=None) -> CycleAnalysisOrchestrationResult:
        """Archives only the workspace belonging to a confirmed stopped process group."""
        self.has_active_process_group()
        attempt_id = uuid.uuid4().hex
        try:
            directory = workspace(self.runtime_root / "analysis", cycle_id, attempt_id)
        except (FileNotFoundError, ValueError):
            directory = None
        try:
            result = self._analyze(cycle_id, attempt_id, directory, round_number)
        except CycleAnalysisOrchestrationError as error:
            if error.code != "analysis_worker_termination_failed":
                if self.memory_monitor:
                    self._monitor_call("finish", attempt_id, error.code)
                self._finish_diagnostics(directory, error.stage, error.code, error.message)
            raise
        if self.memory_monitor:
            self._monitor_call("finish", attempt_id, "success_reused" if result.idempotent_replay else "success_recomputed")
        self._finish_diagnostics(directory, "orchestration", "analysis_leftover_workspace",
                                 "Android analysis left unpublished work")
        return result

    def _monitor_call(self, method, *args, fallback=None):
        """Keep the observer outside every business success/ownership decision."""
        try:
            return getattr(self.memory_monitor, method)(*args)
        except Exception:
            return fallback

    def _finish_diagnostics(self, directory: Optional[Path], stage: str, code: str, message: str) -> None:
        """Keeps an I/O error in diagnostic housekeeping out of generation state."""
        if directory is not None:
            try:
                self._diagnostic_finisher(directory, stage=stage, code=code, message=message)
            except (OSError, ValueError, KeyError, TypeError):
                logging.getLogger("ios_coverage_server").warning(
                    "Android diagnostic workspace could not be archived")

    def _analyze(
        self, cycle_id: str, attempt_id: str, directory: Optional[Path], round_number=None
    ) -> CycleAnalysisOrchestrationResult:
        """Executes one attempt without allowing shutdown to leave child commands alive."""
        with self._lock:
            if self._stopping:
                raise self._cancelled_error()
            if self._active is not None:
                if self._group_exists(self._active.pid):
                    raise self._termination_failed_error()
                self._active = None
            command = list(self.command_factory(cycle_id))
            environment = clean_environment(dict(os.environ))
            environment[ATTEMPT_ENV] = attempt_id
            if round_number is not None:
                environment["COVERAGE_ROUND_NUMBER"] = str(round_number)
            else:
                environment.pop("COVERAGE_ROUND_NUMBER",None)
            environment.pop(RUNTIME_LOCK_LEASE_FD_ENV, None)
            inherited_descriptors = ()
            if self.runtime_lock_descriptor is not None:
                environment[RUNTIME_LOCK_LEASE_FD_ENV] = str(
                    self.runtime_lock_descriptor
                )
                inherited_descriptors = (self.runtime_lock_descriptor,)
            stage_fd, stage_environment = (self._monitor_call("worker_channel", attempt_id, fallback=(None, {}))
                                           if self.memory_monitor else (None, {}))
            environment.update(stage_environment)
            if stage_fd is not None:
                inherited_descriptors += (stage_fd,)
            try:
                process = subprocess.Popen(
                    command,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    start_new_session=True,
                    close_fds=True,
                    pass_fds=inherited_descriptors,
                    env=environment,
                    # Resolve the installed worker from this checkout, regardless of
                    # the service caller's cwd or an unrelated package at that path.
                    cwd=REPOSITORY_ROOT,
                )
            except OSError as error:
                raise CycleAnalysisOrchestrationError(
                    "orchestration",
                    "analysis_worker_start_failed",
                    "background analysis process could not be started",
                ) from error
            finally:
                if stage_fd is not None:
                    os.close(stage_fd)
            self._active = process
            if self.memory_monitor:
                try:
                    metadata = dict(cycle=cycle_id, **execution_metadata())
                    metadata.setdefault('round', round_number or 1)
                    if self.memory_metadata:
                        metadata.update(self.memory_metadata(cycle_id))
                    self.memory_monitor.begin(attempt_id, process.pid, metadata, stage_environment.get(TOKEN_ENV))
                except Exception:
                    self.memory_monitor.error = 'task_context_unavailable'
        transport_error: Optional[Exception] = None
        try:
            stdout, _stderr = process.communicate(input=self.project_registry_json)
        except Exception as error:
            stdout = ""
            transport_error = error

        descendants_lingered = self._group_exists(process.pid)
        termination_error: Optional[Exception] = None
        if descendants_lingered:
            try:
                self._stop_process_group(process)
            except Exception as error:
                termination_error = error
        group_stopped = not self._group_exists(process.pid)
        if group_stopped:
            with self._lock:
                if self._active is process:
                    self._active = None
        if not group_stopped:
            with self._lock:
                if self._active is process:
                    self._unconfirmed_attempt = directory
                    self._memory_unconfirmed_attempt = attempt_id
            raise self._termination_failed_error() from termination_error
        if termination_error is not None:
            error = self._termination_failed_error()
            self._finish_diagnostics(directory, error.stage, error.code, error.message)
            raise error from termination_error

        with self._lock:
            stopping = self._stopping
        if stopping and (process.returncode != 0 or descendants_lingered):
            raise self._cancelled_error()
        if descendants_lingered:
            raise CycleAnalysisOrchestrationError(
                "orchestration",
                "analysis_worker_descendants_leaked",
                "background analysis worker exited before its child commands",
            )
        if transport_error is not None:
            raise self._invalid_response_error() from transport_error
        payload = self._parse_response(stdout)
        if process.returncode != 0 or payload.get("status") != "complete":
            if payload.get("status") == "failed":
                raise CycleAnalysisOrchestrationError(
                    str(payload.get("stage") or "orchestration"),
                    str(payload.get("code") or "analysis_worker_failed"),
                    str(payload.get("message") or "background Cycle analysis failed"),
                )
            raise CycleAnalysisOrchestrationError(
                "orchestration",
                "analysis_worker_failed",
                "background analysis process exited without a valid result",
            )
        result = payload.get("result")
        if not isinstance(result, dict):
            raise self._invalid_response_error()
        identity = result.get("orchestration_input_sha256")
        output_directory = result.get("output_directory")
        summary = result.get("summary")
        replay = result.get("idempotent_replay")
        if (
            not isinstance(identity, str)
            or len(identity) != 64
            or not isinstance(output_directory, str)
            or not output_directory
            or not isinstance(summary, dict)
            or not isinstance(replay, bool)
        ):
            raise self._invalid_response_error()
        return CycleAnalysisOrchestrationResult(
            identity,
            Path(output_directory),
            summary,
            replay,
        )

    def cancel_active(self) -> None:
        """Terminates the active child process group within a fixed grace period."""

        with self._lock:
            self._stopping = True
            process = self._active
        if process is None:
            return
        if self._group_exists(process.pid):
            self._stop_process_group(process)
        self.has_active_process_group()

    def has_active_process_group(self) -> bool:
        """Reports and clears only a process group proven to contain no members."""

        with self._lock:
            process = self._active
        if process is None:
            return False
        if self._group_exists(process.pid):
            return True
        with self._lock:
            if self._active is process:
                self._active = None
                directory, self._unconfirmed_attempt = self._unconfirmed_attempt, None
                monitor_attempt, self._memory_unconfirmed_attempt = self._memory_unconfirmed_attempt, None
            else:
                directory = None
                monitor_attempt = None
        if self.memory_monitor and monitor_attempt:
            self._monitor_call("finish", monitor_attempt, "termination_failure_group_later_absent")
        self._finish_diagnostics(directory, "orchestration", "analysis_worker_termination_failed",
                                 "Android analysis worker did not stop within its grace period")
        return False

    def _stop_process_group(self, process: subprocess.Popen) -> None:
        """Terminates and confirms every process in one owned execution group."""

        self._signal_group(process, signal.SIGTERM)
        if self._wait_for_group_exit(process.pid, self.terminate_grace_seconds):
            return
        self._signal_group(process, signal.SIGKILL)
        if not self._wait_for_group_exit(process.pid, self.kill_grace_seconds):
            raise RuntimeError("background analysis process could not be terminated")

    def _worker_command(self, cycle_id: str) -> Sequence[str]:
        """Builds the fixed internal worker argv without a shell or caller-controlled path."""

        return (
            sys.executable,
            "-m",
            "ioscoverage.analysis.process_worker",
            "--runtime-root",
            str(self.runtime_root),
            "--enabled-platforms",
            ",".join(sorted(self.enabled_platforms)),
            "--cycle-id",
            cycle_id,
        ) + (("--developer-dir", str(self.developer_dir)) if self.developer_dir is not None else ())

    def _parse_response(self, stdout: str) -> Mapping[str, object]:
        """Accepts exactly one bounded JSON document from the private worker."""

        encoded = stdout.encode("utf-8")
        if not encoded or len(encoded) > MAX_WORKER_RESPONSE_BYTES:
            raise self._invalid_response_error()
        try:
            payload = json.loads(stdout)
        except (TypeError, ValueError) as error:
            raise self._invalid_response_error() from error
        if not isinstance(payload, dict):
            raise self._invalid_response_error()
        return payload

    @staticmethod
    def _signal_group(process: subprocess.Popen, signal_number: int) -> None:
        """Signals only the new process group owned by this execution boundary."""

        try:
            os.killpg(process.pid, signal_number)
        except ProcessLookupError:
            return

    @staticmethod
    def _group_exists(process_group_id: int) -> bool:
        """Treats denied probes as active until group absence can be confirmed."""

        try:
            os.killpg(process_group_id, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            # A disappearing group may briefly deny the probe before ESRCH.
            # Uncertainty must keep ownership and the cleanup barrier intact.
            return True
        return True

    @classmethod
    def _wait_for_group_exit(cls, process_group_id: int, timeout: float) -> bool:
        """Waits only to a deadline for every child command in the group to exit."""

        deadline = time.monotonic() + timeout
        while cls._group_exists(process_group_id) and time.monotonic() < deadline:
            time.sleep(0.01)
        return not cls._group_exists(process_group_id)

    @staticmethod
    def _cancelled_error() -> CycleAnalysisOrchestrationError:
        """Returns the stable internal cancellation used only during server shutdown."""

        return CycleAnalysisOrchestrationError(
            "orchestration",
            "analysis_cancelled",
            "background Cycle analysis was cancelled during server shutdown",
        )

    @staticmethod
    def _invalid_response_error() -> CycleAnalysisOrchestrationError:
        """Returns a stable error without exposing child stderr or private paths."""

        return CycleAnalysisOrchestrationError(
            "orchestration",
            "analysis_worker_invalid_response",
            "background analysis process returned an invalid result",
        )

    @staticmethod
    def _termination_failed_error() -> CycleAnalysisOrchestrationError:
        """Returns the fail-closed error while process-group ownership is unresolved."""

        return CycleAnalysisOrchestrationError(
            "orchestration",
            "analysis_worker_termination_failed",
            "background analysis process group could not be stopped safely",
        )
