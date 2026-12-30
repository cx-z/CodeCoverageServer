"""Keep embedded patch headers as ordinary content inside an outer Git hunk."""

from pathlib import Path
import json
import subprocess
import tempfile
import unittest

from ioscoverage.analysis.diff.git_diff_parser import (
    GitDiffParseError, GitFileStatus, parse_name_status_z, parse_unified_zero_patch,
)
from ioscoverage.integrations.git_repository import GitRepository
from ioscoverage.analysis.android.analyzer import AndroidCycleAnalyzer


class NestedPatchTextTests(unittest.TestCase):
    def real_diff(self, before, after):
        """Use real Git framing, including its missing-final-newline markers."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        def git(*args):
            return subprocess.check_output(['git', '-C', str(root), *args], text=True).strip()
        git('init', '-q')
        commits = []
        for source in (before, after):
            (root/'notes.md').write_text(source)
            git('add', 'notes.md')
            git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.test',
                'commit', '-qm', 'fixture')
            commits.append(git('rev-parse', 'HEAD'))
        self.repository = GitRepository(root)
        self.manifest = dict(merge_base_sha=commits[0], git_sha=commits[1], build_id='fixture')
        status, patch = self.repository.diff_text(*commits)
        return parse_unified_zero_patch(patch, parse_name_status_z(status))[0]

    def test_added_and_removed_embedded_headers_keep_exact_coordinates(self):
        """Plus/minus payload prefixes cannot be confused with outer file headers."""
        result = self.real_diff('heading\n--- old\n+++ old\n----\n',
            'heading\n--- new\n+++ new\n++++ b/Example.kt\n----\n')
        self.assertEqual(result.changed_new_lines, (2, 3, 4))
        self.assertEqual(result.deleted_excluded, 2)

    def test_embedded_headers_without_final_newline(self):
        """The no-newline marker still consumes neither old nor new coordinates."""
        result = self.real_diff('--- before', '+++ after')
        self.assertEqual(result.changed_new_lines, (1,))
        self.assertEqual(result.deleted_excluded, 1)

    def test_markdown_stays_outside_the_measurable_denominator(self):
        """Android still classifies the parsed documentation row as not measurable."""
        self.real_diff('--- before', '+++ after')
        bundle = {'source-index.json': json.dumps(dict(roots=[])).encode()}
        lines, counts, _ = AndroidCycleAnalyzer._diff(
            None, self.repository, self.manifest, bundle, [], 'a'*64)
        self.assertEqual(counts['not_measurable'], 1)
        self.assertEqual(counts['measurable'], 0)
        self.assertEqual(counts['unknown'], 0)
        self.assertEqual(lines[0]['reason'], 'non_instrumented_file_type')

    def test_invalid_or_inconsistent_hunks_still_reject(self):
        """Recognizing payload prefixes does not relax framing or exact hunk lengths."""
        prefix = 'diff --git a/notes.md b/notes.md\n--- a/notes.md\n+++ b/notes.md\n'
        status = [GitFileStatus('M', 'notes.md', 'notes.md', None)]
        for body in ('@@ -1 +1 @@\n-old\n+new\n++++ extra\n',
                     '@@ -1 +1,2 @@\n-old\n++++ short\n',
                     '@@ -1 +1 @@\n-old\ninvalid\n'):
            with self.subTest(body=body), self.assertRaises(GitDiffParseError):
                parse_unified_zero_patch(prefix+body, status)
