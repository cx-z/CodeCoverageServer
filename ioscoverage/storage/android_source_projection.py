"""Completion-bound frozen Android Build-source projection, version 1."""

from collections import Counter
import hashlib
import json

from ioscoverage.analysis.android.build_sources import (
    FORMAT, OUTPUT, source_counts, source_detail, source_id, source_summary,
)
from ioscoverage.analysis.android.publication import identity
from ioscoverage.analysis.android.measurability import validate_file_fact


def validate_outputs(inputs, outputs, *, supported):
    """Enforce the new output role and reject mixed or undeclared projections."""
    if 'source_projection' in inputs:
        if not supported or inputs['source_projection'] != FORMAT:
            raise ValueError('unsupported Android Build source projection')
        if OUTPUT not in outputs or any(name.startswith('build-source-files/') for name in outputs):
            raise ValueError('invalid Android Build source projection outputs')
    elif OUTPUT in outputs:
        raise ValueError('Android Build source projection has no input policy')


class SourceProjection:
    """Verify frozen file summaries and retain only the requested instruction rows."""

    def __init__(self, store, directory, inputs, raw, summary, *, file_id, full):
        # This sidecar scales with the whole Build. The formal completion
        # verifies the required output before the projection proof parses it.
        path = directory / OUTPUT
        if not path.is_file() or path.is_symlink():
            raise ValueError('Android Build source projection is missing or unsafe')
        with path.open(encoding='utf-8') as stream:
            document = json.load(stream)
        if (not isinstance(document, dict) or set(document) != {'format', 'input_set_sha256', 'files'}
                or document['format'] != FORMAT or document['input_set_sha256'] != identity(inputs)):
            raise ValueError('Android Build source projection identity differs')
        sources = store._load_json(raw['fixed_directory'] / 'source-index.json')['files']
        files = summary['build_source_files']
        frozen = document['files']
        if not all(isinstance(items, list) for items in (sources, files, frozen)) or not (
                len(sources) == len(files) == len(frozen)):
            raise ValueError('Android Build source projection inventory differs')

        self.raw = raw
        self.checked_files = {}
        self.selected = None
        self.measured = {}
        seen = set()
        for source, file, entry in zip(sources, files, frozen):
            expected_id = source_id(source)
            if expected_id in seen:
                raise ValueError('duplicate Android Build source identity')
            seen.add(expected_id)
            excluded = self._exclusions(entry, expected_id, classification='measurability' in inputs)
            if any(type(file[state]) is not int or file[state] < 0 for state in
                   ('covered', 'uncovered', 'unknown', 'not_measurable', 'measurable')):
                raise ValueError('invalid Android Build source summary counters')
            expected = source_counts(entry['line_count'], excluded, file)
            if expected['unknown'] < 0 or file != source_summary(source, expected, classification=entry.get('classification')):
                raise ValueError('Android Build source summary differs')
            selected = expected_id == file_id
            if full or selected:
                item = (source, file, entry['line_count'], excluded, Counter())
                self.checked_files[source['source_root_id'], source['path']] = item
                if selected:
                    self.selected = item

    @staticmethod
    def _exclusions(entry, file_id, *, classification=False):
        """Decode strictly ordered, unique coordinates and published reason strings."""
        fields = {'file_id', 'line_count', 'excluded'} | ({'classification'} if classification else set())
        if (not isinstance(entry, dict) or set(entry) != fields
                or entry['file_id'] != file_id or type(entry['line_count']) is not int
                or entry['line_count'] < 0 or not isinstance(entry['excluded'], list)):
            raise ValueError('invalid Android Build source projection file')
        validate_file_fact(entry.get('classification'))
        previous, excluded = 0, {}
        for pair in entry['excluded']:
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError('invalid Android Build source exclusion')
            number, reason = pair
            if (type(number) is not int or not previous < number <= entry['line_count']
                    or not isinstance(reason, str) or not reason):
                raise ValueError('invalid Android Build source exclusion coordinate or reason')
            excluded[number] = reason
            previous = number
        return excluded

    def observe(self, row):
        """Consume a formal row during its existing whole-Build logical proof."""
        item = self.checked_files.get((row['source_root_id'], row['path']))
        # v1 matches the materializer's source iteration, including its bounds.
        if item is None or row['line'] > item[2]:
            return
        _, _, _, excluded, measured = item
        if row['line'] in excluded or row['state'] not in ('covered', 'uncovered'):
            raise ValueError('Android Build source states overlap or differ')
        measured[row['state']] += 1
        if item is self.selected:
            self.measured[row['line']] = row

    def finish(self):
        """Check the selected or full coordinate scope before exposing any detail."""
        detail = None
        for item in self.checked_files.values():
            source, file, line_count, excluded, measured = item
            if file != source_summary(source, source_counts(line_count, excluded, measured), classification=file.get('classification')):
                raise ValueError('Android Build source formal counters differ')
            name = 'source-snapshots/' + source['sha256']
            descriptor = self.raw['fixed_outputs'][name]
            path = self.raw['fixed_directory'] / name
            if path.is_symlink() or path.parent.is_symlink():
                raise ValueError('unsafe Android Build source snapshot')
            with path.open('rb') as stream:
                content = stream.read(descriptor['size'] + 1)
            if len(content) != descriptor['size'] or hashlib.sha256(content).hexdigest() != source['sha256']:
                raise ValueError('Android Build source snapshot changed')
            lines = content.decode('utf-8').splitlines()
            if len(lines) != line_count:
                raise ValueError('Android Build source line count differs')
            if item is self.selected:
                detail = source_detail(file, lines, excluded, self.measured)
        return detail
