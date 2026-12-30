"""Freeze Build-source decisions separately from the MR diff denominator."""

import hashlib
import json
from collections import Counter

from .publication import identity, write
from .measurability import Classifier


FORMAT = 'android-build-source-projection/1'
OUTPUT = 'build-source-projection.json'


def source_id(source):
    """Keep roots distinct even when they contain the same repository path."""
    return identity(['android-build-source', source['source_root_id'], source['path']])


def source_summary(source, counts, *, classification=None):
    """Preserve the original public file descriptor and four-state counters."""
    return dict(file_id=source_id(source), source_root_id=source['source_root_id'],
                repo_relative_path=source['path'], kind='build_source', source_sha256=source['sha256'],
                module_id=source['module_id'], measurable=counts['covered'] + counts['uncovered'],
                **(dict(classification=classification) if classification is not None else {}), **counts)


def source_counts(line_count, excluded, measured):
    """Account for unlisted coordinates as unknown under the v1 projection."""
    return dict(covered=measured['covered'], uncovered=measured['uncovered'],
                not_measurable=len(excluded),
                unknown=line_count - len(excluded) - measured['covered'] - measured['uncovered'])


def source_detail(file, lines, excluded, measured):
    """Expand frozen v1 rules for exactly one file, preserving UTF-8 text and order."""
    detail = []
    for number, text in enumerate(lines, 1):
        item = measured.get(number)
        if item is not None:
            state = item['state']
            if item.get('historical_evidence'):
                reason = 'compiler_proven_history'
            else:
                reason = 'all_instructions_hit' if state == 'covered' else 'missed_instructions'
        elif number in excluded:
            state, reason = 'not_measurable', excluded[number]
        else:
            state, reason = 'unknown', 'no_measurable_mapping'
        detail.append(dict(coverage_engine='jacoco', new_line_number=number, source_text=text,
                           source_text_sha256=hashlib.sha256(text.encode()).hexdigest(),
                           state=state, reason=reason, instruction_evidence=item))
        if state == 'not_measurable' and file.get('classification', {}).get('reason') == reason:
            detail[-1]['proof_kind'] = file['classification']['proof_kind']
    return dict(file=file, lines=detail)


def publish_sources(staging, bundle, evidence, compiled_exclusions=None, *, inputs=None, classifier=None):
    """Freeze non-measurable reasons, or write legacy detail for compatible rollback."""
    sources = json.loads(bundle['source-index.json'])
    classifier = classifier if classifier is not None else Classifier()
    by_file = {}
    for line in evidence:
        by_file.setdefault((line['source_root_id'], line['path']), {})[line['line']] = line
    compiled = {}
    for (root, path, number), reason in (compiled_exclusions or {}).items():
        compiled.setdefault((root, path), {})[number] = reason

    projected = inputs is not None and inputs.get('source_projection') == FORMAT
    directory = staging / 'build-source-files'
    if not projected:
        directory.mkdir()
    files, frozen = [], []
    for source in sources['files']:
        key = source['source_root_id'], source['path']
        content = bundle[source['archive_path']].decode('utf-8')
        lines = content.splitlines()
        measured = {number: row for number, row in by_file.get(key, {}).items() if number <= len(lines)}
        excluded = classifier.excluded_lines(source['path'], content, root=source['source_root_id'],
            module=source['module_id'], measured=measured, compiled=compiled.get(key, {}))
        excluded = {number: reason for number, reason in excluded.items()
                    if 1 <= number <= len(lines) and number not in measured}
        counts = source_counts(len(lines), excluded, Counter(row['state'] for row in measured.values()))
        fact = classifier.file_fact(source['path'], content, root=source['source_root_id'],
                                    module=source['module_id'], measured=bool(measured))
        file = source_summary(source, counts, classification=fact)
        files.append(file)
        if projected:
            frozen.append(dict(file_id=file['file_id'], line_count=len(lines),
                               excluded=sorted(excluded.items()),
                               **(dict(classification=fact) if inputs is not None and 'measurability' in inputs else {})))
        else:
            write(directory / (file['file_id'] + '.json'), source_detail(file, lines, excluded, measured))
    if projected:
        write(staging / OUTPUT, dict(format=FORMAT, input_set_sha256=identity(inputs), files=frozen))
    return files
