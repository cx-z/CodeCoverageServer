"""RequestMixin for the stable HTTP boundary."""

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
from ioscoverage.integrations.xcode_artifacts import ArtifactValidationError
from ioscoverage.storage.analysis_state import AnalysisStateStoreError
from ioscoverage.storage.coverage_store import CoverageStoreError
from ioscoverage.storage.reports import CoverageReportError
from ioscoverage.server.config import *
from ioscoverage.web.pages.cycles import render_cycle_list_page
from ioscoverage.web.pages.report import render_coverage_report_page


class RequestMixin:
    def _read_json_body(self, maximum_bytes=MAX_JSON_BYTES, *, strict=False) -> Dict[str, object]:
        """Reads one small JSON object with an explicit content type and length."""

        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json":
            raise CoverageStoreError("json_required", "Content-Type must be application/json")
        content_length = self._parse_content_length()
        if content_length is None:
            raise CoverageStoreError("content_length_required", "Content-Length is required")
        if content_length <= 0 or content_length > maximum_bytes:
            raise CoverageStoreError("request_too_large", "JSON request exceeds endpoint limit")
        body = self.rfile.read(content_length)
        if len(body) != content_length:
            raise CoverageStoreError("incomplete_request", "request body ended early")
        try:
            value=body.decode('utf-8')
        except UnicodeError as error:
            raise CoverageStoreError('invalid_json','request must be valid UTF-8 JSON') from error
        return self._decode_json_field(value, "request", strict=strict)
    def _decode_json_field(self, value: str, field_name: str, *, strict=False) -> Dict[str, object]:
        """Decodes one JSON object and rejects arrays or scalar payloads."""

        try:
            def pairs(items):
                result={}
                for key,item in items:
                    if key in result: raise ValueError('duplicate JSON key')
                    result[key]=item
                return result
            def integer(text):
                if len(text)>20: raise ValueError('JSON integer exceeds bound')
                return int(text)
            def floating(text):
                import math
                number=float(text)
                if not math.isfinite(number): raise ValueError('nonfinite JSON number')
                return number
            def constant(text): raise ValueError('nonfinite JSON constant')
            payload = json.loads(value, **(dict(object_pairs_hook=pairs,parse_int=integer,
                parse_float=floating,parse_constant=constant) if strict else {}))
            if strict:
                frames=[iter((payload,))]
                while frames:
                    try:item=next(frames[-1])
                    except StopIteration:
                        frames.pop();continue
                    if isinstance(item,(dict,list)):
                        if len(frames)>64: raise ValueError('JSON nesting exceeds bound')
                        frames.append(iter(item.values() if isinstance(item,dict) else item))
        except (TypeError, ValueError, UnicodeError, RecursionError):
            raise CoverageStoreError("invalid_json", field_name + " must be valid UTF-8 JSON")
        if not isinstance(payload, dict):
            raise CoverageStoreError("invalid_json", field_name + " must be a JSON object")
        return payload
    def _parse_content_length(self) -> Optional[int]:
        """Parses a non-negative Content-Length header without accepting junk."""

        raw_value = self.headers.get("Content-Length")
        if raw_value is None:
            return None
        try:
            return int(raw_value, 10)
        except ValueError:
            return None

    def _has_valid_empty_body_framing(self) -> bool:
        """Accepts no framing or one numeric zero length and rejects transfer coding."""

        if self.headers.get("Transfer-Encoding") is not None:
            return False
        values = self.headers.get_all("Content-Length") or []
        if not values:
            return True
        if len(values) != 1:
            return False
        value = values[0].strip()
        return bool(value) and value.isascii() and not value.strip("0")
