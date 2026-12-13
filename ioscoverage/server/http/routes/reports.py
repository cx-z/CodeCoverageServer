"""ReportRoutesMixin for the stable HTTP boundary."""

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
from urllib.parse import parse_qs, urlsplit

from ioscoverage.analysis.scheduler import AnalysisSchedulerError
from ioscoverage.integrations.gitlab_mr import GitLabMRClientError
from ioscoverage.integrations.xcode_artifacts import ArtifactValidationError
from ioscoverage.storage.analysis_state import AnalysisStateStoreError
from ioscoverage.storage.coverage_store import CoverageStoreError
from ioscoverage.storage.reports import CoverageReportError
from ioscoverage.server.config import *
from ioscoverage.web.pages.cycles import render_cycle_list_page
from ioscoverage.web.pages.report import render_coverage_report_page


class ReportRoutesMixin:
    def _handle_cycle_presentation_get(self, cycle_id: str) -> None:
        """Reads latest MR summary or an issued immutable detail under the report boundary."""

        resolver = self.config.merge_request_coverage_resolver
        if resolver is None:
            self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "merge_request_coverage_resolver_unavailable"})
            return
        try:
            query = parse_qs(urlsplit(self.path).query, keep_blank_values=True, max_num_fields=3)
            if query and (set(query) != {"page_version", "presentation_id", "file_id"}
                          or any(len(values) != 1 for values in query.values())):
                raise CoverageStoreError("invalid_fields", "MR detail identity is invalid")
            params = {key: values[0] for key, values in query.items()}
            if params and (re.fullmatch(r"[1-9][0-9]{0,18}", params["page_version"]) is None
                           or any(re.fullmatch(r"[0-9a-f]{64}", params[key]) is None
                                  for key in ("presentation_id", "file_id"))):
                raise CoverageStoreError("invalid_fields", "MR detail identity is invalid")
            document = resolver.resolve_cycle_presentation(cycle_id, **params)
            if not params and document.get("presentation_id") is not None:
                document["can_manage_mr_line_marks"] = self._can_manage_mr_line_marks(
                    cycle_id, self._resolve_principal())
        except GitLabMRClientError as error:
            self._send_gitlab_error(error)
            return
        except CoverageReportError as error:
            self._send_report_error(error)
            return
        except (CoverageStoreError, ValueError) as error:
            self._send_domain_error(error)
            return
        self._send_json(HTTPStatus.OK, document)

    def _can_manage_mr_line_marks(self, cycle_id, principal):
        """Uses the same admin/submitter rule as the known-Cycle Web operation."""

        return principal.kind == "web_user" and (
            principal.role == "admin" or (
                principal.role == "developer" and self.config.coverage_store.user_submitted_cycle(
                    str(principal.user_id), cycle_id)))

    def _handle_mr_line_mark_post(self, cycle_id, principal):
        """Writes an opaque current-MR row action after Web authorization."""

        resolver = self.config.merge_request_coverage_resolver
        if resolver is None:
            self._send_json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": "merge_request_coverage_resolver_unavailable"})
            return
        try:
            if not self._can_manage_mr_line_marks(cycle_id, principal):
                raise CoverageStoreError("cycle_not_found", "cycle_id is not registered")
            payload = self._read_json_body()
            self._validate_mr_line_mark(payload)
            document = resolver.write_cycle_mark(cycle_id, str(principal.user_id), payload)
        except GitLabMRClientError as error:
            self._send_gitlab_error(error)
            return
        except CoverageReportError as error:
            self._send_report_error(error)
            return
        except (CoverageStoreError, ValueError) as error:
            self._send_domain_error(error)
            return
        self._send_json(HTTPStatus.OK, document)

    @staticmethod
    def _validate_mr_line_mark(payload):
        """Accepts only server-issued presentation, file, row and annotation identities."""

        fields = {"action", "page_version", "presentation_id", "file_id", "line"}
        action = payload.get("action")
        if action == "revoke":
            fields.add("annotation_id")
        if (action not in ("mark", "revoke") or set(payload) != fields
                or type(payload["line"]) is not int or not 0 < payload["line"] < 2**63):
            raise CoverageStoreError("invalid_fields", "MR line action is invalid")
        patterns = {"page_version": r"[1-9][0-9]{0,18}", "presentation_id": r"[0-9a-f]{64}",
                    "file_id": r"[0-9a-f]{64}"}
        if action == "revoke":
            patterns["annotation_id"] = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
        if any(not isinstance(payload[key], str) or re.fullmatch(pattern, payload[key]) is None
               for key, pattern in patterns.items()):
            raise CoverageStoreError("invalid_fields", "MR line action is invalid")

    def _handle_report_page(self, cycle_id: str) -> None:
        """Returns a data-free report shell; JSON data remains Bearer protected."""

        try:
            body = render_coverage_report_page(cycle_id)
        except (ValueError, AttributeError):
            self._send_json(
                HTTPStatus.BAD_REQUEST,
                {"error": "invalid_uuid", "message": "cycle_id must be canonical"},
            )
            return
        self._send_html(HTTPStatus.OK, body)
    def _handle_report_get(self, cycle_id: str) -> None:
        """Returns latest summary and server-issued file IDs without local paths."""

        report_store = self.config.report_store
        if report_store is None:
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE, {"error": "report_store_unavailable"}
            )
            return
        try:
            document = report_store.get_report(cycle_id)
        except CoverageReportError as error:
            self._send_report_error(error)
            return
        self._send_json(HTTPStatus.OK, document)
    def _handle_report_file_get(self, cycle_id: str, file_id: str) -> None:
        """Returns changed lines selected by an opaque file ID, never a path."""

        report_store = self.config.report_store
        if report_store is None:
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE, {"error": "report_store_unavailable"}
            )
            return
        try:
            document = report_store.get_file(cycle_id, file_id)
        except CoverageReportError as error:
            self._send_report_error(error)
            return
        self._send_json(HTTPStatus.OK, document)
