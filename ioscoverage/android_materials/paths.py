from pathlib import PurePosixPath

MAX_PATH = 512


def _path(value, *, allow_root=False):
    if not isinstance(value, str) or not value or len(value) > MAX_PATH:
        raise ValueError("classification path is invalid")
    if any(ord(c) < 32 for c in value) or "\\" in value or value.startswith("/"):
        raise ValueError("classification path must be repository-relative")
    parsed = PurePosixPath(value)
    if (not allow_root and value == ".") or any(part in ("", ".", "..") for part in parsed.parts):
        raise ValueError("classification path escapes repository root")
    normalized = parsed.as_posix()
    if normalized != value:
        raise ValueError("classification path is not normalized")
    return normalized
