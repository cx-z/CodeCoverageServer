"""RunStoreMixin responsibility extracted from the stable storage facade."""

import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO, Dict, Iterator, List, Mapping, Optional, Tuple

from ioscoverage.integrations.xcode_artifacts import ArtifactValidationError
from ioscoverage.integrations.git_repository import GitRepositoryError
from ioscoverage.storage.analysis_state import AnalysisStateStore
from ioscoverage.storage.common import *
from ioscoverage.storage.profile_format import payload_name, profile_extension
from ioscoverage.storage.run_aggregation import validate_aggregation
from ioscoverage.storage.android_contract import validate_run, run_matches_build


class RunStoreMixin:
    def save_run(
        self,
        metadata: Mapping[str, object],
        declared_sha256: str,
        filename: str,
        profile_stream: BinaryIO,
        max_profile_bytes: int,
    ) -> Tuple[Dict[str, object], bool]:
        """Persists one raw or indexed object with strict metadata/payload idempotency."""

        normalized = self._validate_run_metadata(metadata)
        declared_sha256 = declared_sha256.lower()
        if not SHA256_PATTERN.fullmatch(declared_sha256):
            raise CoverageStoreError("invalid_sha256", "sha256 must be 64 lowercase hex digits")
        run_id = str(normalized["run_id"])
        cycle_id = str(normalized["cycle_id"])
        build_id = str(normalized["build_id"])
        extension = profile_extension(metadata)
        if filename.lower() != run_id + extension:
            raise CoverageStoreError(
                "invalid_profile_filename", "profile filename must be <run_id>" + extension
            )
        metadata_bytes = self._canonical_json_bytes(metadata)
        metadata_sha256 = hashlib.sha256(metadata_bytes).hexdigest()

        with self._mutation_lock:
            cycle = self.get_cycle(cycle_id)
            definition = self.project_definition(cycle["project"])
            android = metadata.get("schema_version") == 2
            if android != (definition.platform == "android") or (android and metadata["application_id"] not in definition.allowed_application_ids):
                raise CoverageStoreError("run_project_mismatch", "Run platform or application is not allowed")
            registered_build = self._find_build(build_id)
            if registered_build is not None and registered_build["cycle_id"] != cycle_id:
                raise CoverageStoreError(
                    "build_cycle_mismatch",
                    "build_id is registered under a different cycle_id",
                )
            if registered_build is not None and not run_matches_build(metadata, json.loads(registered_build["manifest_json"])):
                raise CoverageStoreError("run_build_mismatch", "Run does not match its immutable Build")
            existing = self._find_run(run_id)
            if existing is not None:
                replay_size = self._verify_stream(
                    profile_stream, declared_sha256, None, max_profile_bytes
                )
                identical = (
                    existing["cycle_id"] == cycle_id
                    and existing["build_id"] == build_id
                    and existing["payload_sha256"] == declared_sha256
                    and existing["payload_size"] == replay_size
                    and existing["metadata_sha256"] == metadata_sha256
                )
                if not identical:
                    raise CoverageStoreError(
                        "run_id_conflict",
                        "run_id is already stored with different metadata or profile content",
                    )
                self._assert_run_files_exist(cycle_id, run_id)
                archived=self.archived_receipt("run",existing)
                if android or archived:
                    base = self._run_directory(cycle_id, run_id)
                    if (base / payload_name(metadata)).exists():
                        self._verify_persisted_file(base / payload_name(metadata), replay_size, declared_sha256)
                    expected_metadata = metadata_bytes + b"\n"
                    self._verify_persisted_file(base / "metadata.json", len(expected_metadata), hashlib.sha256(expected_metadata).hexdigest())
                    upload_bytes=(declared_sha256+"\n").encode("ascii")
                    self._verify_persisted_file(base / "upload.sha256",len(upload_bytes),hashlib.sha256(upload_bytes).hexdigest())
                return self.get_run(run_id), True

            with self._database() as connection:
                self._check_round_input(connection, cycle_id, build_id=build_id)
            staging_dir = self._make_staging_directory("run")
            final_dir = self._run_directory(cycle_id, run_id)
            try:
                self._write_bytes(staging_dir / "metadata.json", metadata_bytes + b"\n")
                actual_size = self._write_verified_stream(
                    profile_stream,
                    staging_dir / payload_name(metadata),
                    declared_sha256,
                    None,
                    max_profile_bytes,
                )
                if extension == ".exec":
                    from ioscoverage.storage.android_exec import validate_exec
                    with (staging_dir / payload_name(metadata)).open("rb") as profile:
                        validate_exec(profile)
                if extension == ".profdata":
                    with (staging_dir / payload_name(metadata)).open("rb") as profile:
                        header = profile.read(16)
                    if len(header) < 16 or header[:8] != bytes.fromhex("ff6c70726f666981"):
                        raise CoverageStoreError("invalid_metadata", "indexed payload has no indexed profile header")
                self._write_bytes(staging_dir / "upload.sha256", (declared_sha256 + "\n").encode("ascii"))
                recovered = self._publish_input(staging_dir, final_dir)
                try:
                    self._insert_run(normalized, metadata_sha256, metadata_bytes.decode("utf-8"), declared_sha256, actual_size)
                except Exception:
                    if not recovered:
                        shutil.rmtree(str(final_dir), ignore_errors=True)
                    raise
            finally:
                if staging_dir.exists():
                    shutil.rmtree(str(staging_dir), ignore_errors=True)
        return self.get_run(run_id), False
    def get_run(self, run_id: str) -> Dict[str, object]:
        """Returns one Run without exposing local filesystem paths."""

        run_id = self._require_uuid_value(run_id, "run_id")
        row = self._find_run(run_id)
        if row is None:
            raise CoverageStoreError("run_not_found", "run_id is not stored")
        result = dict(row)
        owner=self.get_round(result['cycle_id'],result['round_number'])
        result['round_lifecycle']=owner['lifecycle']
        result['retirement_state']=self.retirement_status(row)
        result['analysis_available']=owner['lifecycle']!='archived'
        result["metadata"] = json.loads(str(result.pop("metadata_json")))
        result["analyzable"] = bool(result["analyzable"])
        return result
    def _insert_run(
        self,
        normalized: Mapping[str, object],
        metadata_sha256: str,
        metadata_json: str,
        payload_sha256: str,
        payload_size: int,
    ) -> None:
        """Commits Run state based only on whether its exact Build is ready."""

        build = self._find_build(str(normalized["build_id"]))
        build_registered = build is not None and build["cycle_id"] == normalized["cycle_id"]
        state = "uploaded" if build_registered else "pending_build"
        analyzable = 1 if build_registered else 0
        error_message = None if build_registered else "build_not_registered"
        with self._database() as connection:
            connection.execute("BEGIN IMMEDIATE")
            round_state = self._check_round_input(connection,normalized['cycle_id'],build_id=normalized['build_id'])
            connection.execute(
                """
                INSERT INTO runs (
                    id, cycle_id, build_id, schema_version, device_id, process_id,
                    launch_id, captured_at, received_at, metadata_sha256, metadata_json,
                    payload_sha256, payload_size, state, analyzable, error_message, round_number
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    normalized["run_id"],
                    normalized["cycle_id"],
                    normalized["build_id"],
                    normalized.get("schema_version", 1),
                    normalized["device_id"],
                    str(normalized["process_id"]),
                    normalized["launch_id"],
                    normalized["captured_at"],
                    self._utc_now(),
                    metadata_sha256,
                    metadata_json,
                    payload_sha256,
                    payload_size,
                    state,
                    analyzable,
                    error_message,
                    round_state["round_number"],
                ),
            )
            if analyzable:
                AnalysisStateStore.request_in_transaction(
                    connection, normalized["cycle_id"], "run_uploaded",
                    normalized["run_id"], self._utc_now(), **({"task_id":round_state["task_id"]} if round_state["round_number"]>1 else {}),
                )
    def _validate_run_metadata(self, metadata: Mapping[str, object]) -> Dict[str, object]:
        """Validates required Run identity while retaining allowed diagnostic metadata."""

        if metadata.get("schema_version") == 2:
            return validate_run(self, metadata)
        allowed = {
            "schema_version",
            "run_id",
            "cycle_id",
            "build_id",
            "device_id",
            "process_id",
            "launch_id",
            "captured_at",
            "app_state",
            "trigger_reason",
            "profile_format",
            "aggregation",
        }
        self._reject_unknown_fields(metadata, allowed)
        self._require_schema_version(metadata)
        process_id = metadata.get("process_id")
        if not isinstance(process_id, int) or isinstance(process_id, bool) or process_id <= 0:
            raise CoverageStoreError("invalid_metadata", "process_id must be a positive integer")
        captured_at = self._require_text(metadata, "captured_at")
        self._require_timestamp(captured_at, "captured_at")
        normalized: Dict[str, object] = {
            "run_id": self._require_uuid_field(metadata, "run_id"),
            "cycle_id": self._require_uuid_field(metadata, "cycle_id"),
            "build_id": self._require_uuid_field(metadata, "build_id"),
            "device_id": self._require_uuid_field(metadata, "device_id"),
            "process_id": process_id,
            "launch_id": self._require_uuid_field(metadata, "launch_id"),
            "captured_at": captured_at,
        }
        for optional_field in ("app_state", "trigger_reason"):
            if optional_field in metadata:
                normalized[optional_field] = self._require_text(metadata, optional_field)
        validate_aggregation(self, metadata)
        return normalized
    def _assert_run_files_exist(self, cycle_id: str, run_id: str) -> None:
        """Prevents an idempotent response from hiding missing immutable Run files."""

        base = self._run_directory(cycle_id, run_id)
        metadata_path = base / "metadata.json"
        upload_path = base / "upload.sha256"
        row = self._find_run(run_id)
        payload_path = base / payload_name(json.loads(str(row["metadata_json"])))
        if metadata_path.is_file() and upload_path.is_file() and not payload_path.is_file():
            if row is not None and self.retired_path(row,payload_path.relative_to(self.data_dir.parent).as_posix()):
                return
            row = self._find_run(run_id)
            evidence_store = getattr(self, "retained_evidence_store", None)
            if row is not None and evidence_store is not None and evidence_store.run_is_retained(
                cycle_id, str(row["build_id"]), dict(row)
            ):
                return
        if not all(path.is_file() for path in (metadata_path, payload_path, upload_path)):
            raise CoverageStoreError("stored_file_missing", "stored Run payload is missing")
    def _find_run(self, run_id: str) -> Optional[sqlite3.Row]:
        """Reads Run metadata without converting JSON columns."""

        with self._database() as connection:
            return connection.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
