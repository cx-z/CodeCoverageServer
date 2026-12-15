"""Resolve installation configuration against this source repository, never cwd."""

from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent


def repository_path(value: str) -> Path:
    """Accept an explicit external absolute path or a repository-relative path."""

    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise ValueError("configured path must be a non-empty string")
    path = Path(value).expanduser()
    return (REPOSITORY_ROOT / path).resolve()
