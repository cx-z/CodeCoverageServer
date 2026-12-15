"""Portable references to immutable outputs below one analysis root."""

from pathlib import Path, PurePosixPath


RESULT_KINDS = frozenset({
    "single-build", "single-build-diff", "cycle-coverage", "cycle-latest",
    "android-build", "android-fixed",
})


def relative_result_path(root: Path, directory: Path) -> str:
    """Write the location relative to analysis/, independent of its parent path."""

    return directory.resolve().relative_to(root.resolve()).as_posix()


def resolve_result_path(root: Path, value: str) -> Path:
    """Rebind only fixed result layouts; never access a historical external root.

    Legacy absolute references retain their analysis-directory suffix. Consumers
    still prove the exact Cycle/Build/input layout and completion/file hashes.
    No historical file, manifest or database row is rewritten during this read.
    """

    if not isinstance(value, str) or not value or "\x00" in value or "\\" in value:
        raise ValueError("invalid analysis reference")
    path = PurePosixPath(value)
    if ".." in path.parts or path.as_posix() != value:
        raise ValueError("non-canonical analysis reference")
    root = root.resolve()
    if path.is_absolute():
        try:
            relative = Path(value).relative_to(root)
        except ValueError:
            # Only the managed analysis layout is relocatable, never arbitrary
            # external paths or the files at those old locations.
            anchors = [i for i, part in enumerate(path.parts) if part == root.name]
            if len(anchors) != 1:
                raise ValueError("legacy analysis root is ambiguous")
            relative = Path(*path.parts[anchors[0] + 1:])
    else:
        relative = Path(*path.parts)
    if not relative.parts or relative.parts[0] not in RESULT_KINDS:
        raise ValueError("unknown analysis result layout")
    # Reject symlink redirection below the configured root as well as traversal.
    candidate = root / relative
    if candidate.resolve() != candidate:
        raise ValueError("unsafe analysis result path")
    return candidate


def result_path_matches(root: Path, value: object, expected: Path) -> bool:
    """Compare a reference with the caller's identity-derived fixed location."""

    try:
        return resolve_result_path(root, value) == expected
    except (OSError, ValueError, TypeError):
        return False
