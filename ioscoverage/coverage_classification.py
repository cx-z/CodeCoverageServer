"""Bounded administrator-owned file-role declarations for the project registry."""

import json
from pathlib import PurePosixPath
MAX_RULES = 256
MAX_PATH = 512
ROLES = frozenset({"host_tool", "documentation_tool", "publishing_configuration", "build_configuration"})


class ClassificationConfigError(ValueError):
    """Raised when trusted classification configuration is malformed or unsafe."""


def _path(value, *, allow_root=False):
    if not isinstance(value, str) or not value or len(value) > MAX_PATH:
        raise ClassificationConfigError("classification path is invalid")
    if any(ord(c) < 32 for c in value) or "\\" in value or value.startswith("/"):
        raise ClassificationConfigError("classification path must be repository-relative")
    parsed = PurePosixPath(value)
    if (not allow_root and value == ".") or any(part in ("", ".", "..") for part in parsed.parts):
        raise ClassificationConfigError("classification path escapes repository root")
    normalized = parsed.as_posix()
    if normalized != value:
        raise ClassificationConfigError("classification path is not normalized")
    return normalized


def normalize_project_classification(value):
    """Validate and normalize the administrator-owned project role declaration."""
    if value is None:
        return {"schema_version": 1, "non_app_paths": []}
    if not isinstance(value, dict) or set(value) != {"schema_version", "non_app_paths"}:
        raise ClassificationConfigError("coverage_classification fields are invalid")
    try:
        if len(json.dumps(value, ensure_ascii=False).encode()) > 65536:
            raise ClassificationConfigError("coverage_classification exceeds 64 KiB")
    except (TypeError, RecursionError, UnicodeError) as error:
        raise ClassificationConfigError("invalid coverage_classification JSON") from error
    if type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise ClassificationConfigError("unsupported coverage_classification schema")
    rules = value["non_app_paths"]
    if not isinstance(rules, list) or len(rules) > MAX_RULES:
        raise ClassificationConfigError("coverage_classification rule limit exceeded")
    result, seen = [], set()
    for rule in rules:
        if not isinstance(rule, dict) or set(rule) != {"path", "match", "role"}:
            raise ClassificationConfigError("classification rule fields are invalid")
        path = _path(rule["path"])
        match, role = rule["match"], rule["role"]
        if not isinstance(match, str) or not isinstance(role, str) or match not in ("file", "directory") or role not in ROLES:
            raise ClassificationConfigError("classification rule role or match is invalid")
        key = path, match
        if key in seen:
            raise ClassificationConfigError("duplicate classification rule")
        for prior in result:
            if prior["path"] == path or (prior["match"] == "directory" and path.startswith(prior["path"] + "/")) or (match == "directory" and prior["path"].startswith(path + "/")):
                raise ClassificationConfigError("overlapping classification rules")
        seen.add(key)
        result.append({"path": path, "match": match, "role": role})
    result.sort(key=lambda item: (item["path"], item["match"], item["role"]))
    return {"schema_version": 1, "non_app_paths": result}


def freeze_project_classification(value):
    """Keep registry rules recursively immutable across request and worker owners."""
    normalized = normalize_project_classification(value)
    return tuple((rule["path"], rule["match"], rule["role"])
                 for rule in normalized["non_app_paths"])


def project_classification_document(rules):
    """Return a transport-owned copy of a startup-fixed rule tuple."""
    return {"schema_version": 1, "non_app_paths": [
        dict(path=path, match=match, role=role) for path, match, role in rules]}
