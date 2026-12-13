"""Fixed diff and one-to-one rename proof shared by MR evidence and marks."""

from ioscoverage.analysis.diff.git_diff_parser import parse_name_status_z, parse_unified_zero_patch


def fixed_diff(repository, old_sha, new_sha):
    """Parses the deterministic diff of two fixed commit objects."""

    status, patch = repository.diff_text(old_sha, new_sha)
    return parse_unified_zero_patch(patch, parse_name_status_z(status))


def competing_rename(repository, old_sha, new_sha, old_path, new_path, checks):
    """Caches only fixed, literal-path comparisons within one computation."""

    key = (old_sha, new_sha, old_path, new_path)
    if key not in checks:
        statuses = parse_name_status_z(repository.rename_status(*key))
        checks[key] = any(item.status == "R" and item.old_path == old_path
                          and item.new_path == new_path for item in statuses)
    return checks[key]


def unique_rename(repository, change, diff, old_sha, new_sha, checks):
    """Vetoes competing Git rename identities for either side of a positive rename."""

    sources = (item.old_path for item in diff if item.status in ("D", "R"))
    targets = (item.new_path for item in diff if item.status in ("A", "R"))
    return not any(path != change.old_path and competing_rename(
        repository, old_sha, new_sha, path, change.new_path, checks) for path in sources) and not any(
        path != change.new_path and competing_rename(
            repository, old_sha, new_sha, change.old_path, path, checks) for path in targets)
