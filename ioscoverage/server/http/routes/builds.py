"""BuildRoutesMixin for the stable HTTP boundary."""

from ioscoverage.memory.events import observed

import cgi
import hashlib
import html
import json
import logging
import os
import re
import secrets
import tempfile
import time
import traceback
import uuid
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from http import HTTPStatus
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from ioscoverage.analysis.scheduler import AnalysisSchedulerError
from ioscoverage.integrations.gitlab_mr import GitLabMRClientError
from ioscoverage.integrations.git_sync import RepositorySyncError
from ioscoverage.integrations.xcode_artifacts import ArtifactValidationError
from ioscoverage.storage.analysis_state import AnalysisStateStoreError
from ioscoverage.storage.coverage_store import CoverageStoreError
from ioscoverage.storage.reports import CoverageReportError
from ioscoverage.server.config import *
from ioscoverage.web.pages.cycles import render_cycle_list_page
from ioscoverage.web.pages.report import render_coverage_report_page


class BuildRoutesMixin:
    @observed("build_registration")
    def _handle_build_register(self) -> None:
        """Registers exact artifacts, repairing missing Git objects once before retry."""

        try:
            text_fields, file_fields = self._read_multipart_body(
                {"manifest"}, set(),
                self.config.max_build_artifact_bytes * 3 + MULTIPART_OVERHEAD_BYTES,
                optional_file_fields={"main_executable", "dsym", "debug_dylib", "apk", "analysis_bundle"},
                optional_text_fields={"round_confirmation"},
            )
            manifest = self._decode_json_field(text_fields["manifest"], "manifest")
            artifacts = {
                name: (part.filename or "", part.file) for name, part in file_fields.items()
            }
            try:
                build, duplicate = self.config.coverage_store.register_build(
                    manifest, artifacts, self.config.max_build_artifact_bytes,
                    round_confirmation=text_fields.get("round_confirmation"),
                )
            except CoverageStoreError as error:
                if error.code == "artifact_set_mismatch" and manifest.get("schema_version") != 2 and not {"main_executable", "dsym"}.issubset(file_fields):
                    raise CoverageStoreError("invalid_multipart_fields", "multipart fields do not match the endpoint contract") from error
                synchronizer = self.config.repository_sync_service
                if error.code != "git_object_not_found" or synchronizer is None:
                    raise
                # Git validation precedes all artifact reads and publication. The failed
                # store call has released its mutation guard, so a network wait is safe.
                synchronizer.ensure_cycle(str(manifest["cycle_id"]), tuple(
                    str(manifest[name]).lower() for name in ("git_sha", "target_sha_at_build", "merge_base_sha")))
                build, duplicate = self.config.coverage_store.register_build(
                    manifest, artifacts, self.config.max_build_artifact_bytes,
                    round_confirmation=text_fields.get("round_confirmation"),
                )
        except RepositorySyncError as error:
            self._log_event("repository_sync_failed", level=logging.WARNING, reason=error.code)
            self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": error.code, "message": error.message})
            return
        except (CoverageStoreError, ValueError) as error:
            self._send_domain_error(error)
            return
        self._log_event(
            "build_registered" if not duplicate else "build_replayed",
            build_id=build["id"],
            cycle_id=build["cycle_id"],
            idempotent_replay=duplicate,
        )
        if not duplicate and int(build["pending_runs_promoted"]) > 0:
            self._notify_persisted_analysis_safely(str(build["cycle_id"]), "pending_runs_promoted")
        self._send_json(
            HTTPStatus.OK if duplicate else HTTPStatus.CREATED,
            {
                "status": "registered",
                **({"round_lifecycle": "archived", "analysis_available": False} if build.get('round_lifecycle')=='archived' else {}),
                "build_id": build["id"],
                "cycle_id": build["cycle_id"],
                "artifact_state": build["artifact_state"],
                "pending_runs_promoted": build["pending_runs_promoted"],
                "idempotent_replay": duplicate,
            },
        )
    def _handle_build_get(self, build_id: str) -> None:
        """Returns persisted Build identity, toolchain, UUID, and hash metadata."""

        try:
            build = self.config.coverage_store.get_build(build_id)
        except CoverageStoreError as error:
            self._send_domain_error(error)
            return
        self._send_json(HTTPStatus.OK, {"build": build})
