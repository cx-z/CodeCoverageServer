"""Follow a tracked MR line through one fixed source transition."""

from ioscoverage.analysis.mapping.mr_file_identity import competing_rename, fixed_diff, unique_rename
from ioscoverage.analysis.mapping.mr_lines import verified_line_mapping
from ioscoverage.analysis.mapping.source_region import build_file_line_mapping


class MRMarkIdentity:
    """Reuses one diff and one line map per source file in a reconciliation pass."""

    def __init__(self, repository):
        self.repository = repository
        self.diffs = {}
        self.files = {}
        self.rename_checks = {}

    def follow(self, old_sha, new_sha, path, number):
        """Returns (confirmed, location); a confirmed missing location ends the mark."""

        if old_sha == new_sha:
            return True, (path, number)
        key = (old_sha, new_sha, path)
        if key not in self.files:
            self.files[key] = self._file(*key)
        confirmed, mapping = self.files[key]
        if not confirmed or mapping is None:
            return confirmed, None
        new_path, unchanged, ambiguous_old = mapping
        if number in unchanged:
            return True, (new_path, unchanged[number])
        return number not in ambiguous_old, None

    def _file(self, old_sha, new_sha, path):
        """Distinguishes definite old-side edits from uncertain path or row identity."""

        key = (old_sha, new_sha)
        if key not in self.diffs:
            self.diffs[key] = fixed_diff(self.repository, *key)
        diff = self.diffs[key]
        candidates = [item for item in diff if item.old_path == path]
        if len(candidates) > 1:
            return False, None
        change = candidates[0] if candidates else None
        if change and change.status == "D":
            targets = (item.new_path for item in diff if item.status in ("A", "R"))
            competing = any(competing_rename(self.repository, *key, path, target, self.rename_checks)
                            for target in targets)
            return not competing, None
        if change and (change.status == "T" or change.binary):
            return True, None
        if change and change.status == "R" and not unique_rename(
                self.repository, change, diff, *key, self.rename_checks):
            return False, None
        new_path = change.new_path if change else path
        old = self.repository.source(old_sha, path)
        new = self.repository.source(new_sha, new_path)
        git_map = build_file_line_mapping(new_path, old, new, change)
        valid, ambiguous = verified_line_mapping(old, new, git_map.current_to_historical_lines)
        new_lines = new.splitlines(keepends=True)
        disputed_text = {new_lines[number - 1] for number in ambiguous}
        ambiguous_old = {number for number, text in enumerate(old.splitlines(keepends=True), 1)
                         if text in disputed_text}
        return True, (new_path, {previous: current for current, previous in valid.items()}, ambiguous_old)
