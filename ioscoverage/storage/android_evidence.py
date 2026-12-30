"""Read-only discovery of independently completed Android Build evidence."""

import json
import re
import hashlib

from ioscoverage.analysis.android.publication import identity
from .android_independent_contract import validate_outputs,validate_snapshots


def main_source_bindings(index):
    """Keep main-tree path ownership unique for independent and formal readers."""
    roots = {r['source_root_id'] for r in index['roots'] if r['kind'] == 'main'}
    bindings = {}
    for source in index['files']:
        if source['source_root_id'] not in roots:
            continue
        path = source['path']
        if path in bindings:
            raise ValueError('ambiguous Android main source binding')
        bindings[path] = dict(source_root_id=source['source_root_id'],module_id=source['module_id'])
    return bindings


def file_identity(path):
    """Hash a regular immutable output without following a symlink."""
    if path.is_symlink() or not path.is_file():
        raise ValueError('unsafe Android evidence file')
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for block in iter(lambda:source.read(1024*1024),b''):
            digest.update(block)
    return dict(size=path.stat().st_size,sha256=digest.hexdigest())


def references(root,cycle_id,build_ids=None):
    """Issue content-bound references; incomplete directories never authorize evidence."""
    directory = root/'android-build'/cycle_id
    result = []
    if not directory.exists():
        return result
    if directory.is_symlink():
        raise ValueError('unsafe Android evidence root')
    for build in sorted(directory.iterdir()):
        if build_ids is not None and build.name not in build_ids:
            continue
        if build.is_symlink() or not build.is_dir():
            raise ValueError('unsafe Android Build evidence')
        for completed in sorted(build.iterdir()):
            if not re.fullmatch('[0-9a-f]{64}',completed.name) or completed.is_symlink():
                raise ValueError('unsafe Android evidence identity')
            if (completed/'complete.json').is_file():
                result.append(dict(build_id=build.name,input_set_sha256=completed.name,
                                   completion=file_identity(completed/'complete.json')))
    return result


def load(store,cycle_id,reference, *, validated_graphs=None, line_coordinates=None):
    """Verify the full result before optionally bounding MR-only raw residency.

    Coordinates are an analysis-owned query superset. Ordinary consumers omit
    them and receive the complete main index; all validation runs in either case.
    """
    build_id = store._normalize_uuid(reference['build_id'])
    sha = reference['input_set_sha256']
    if not store._is_sha256(sha):
        raise ValueError('invalid Android evidence identity')
    directory = store.analysis_root/'android-build'/cycle_id/build_id/sha
    if file_identity(directory/'complete.json') != reference['completion']:
        raise ValueError('Android completion changed')
    complete = store._validate_result_directory(directory,'complete.json','cycle_input_set_sha256',sha)
    inputs = json.loads((directory/'inputs.json').read_bytes())
    if identity(inputs) != sha or inputs['cycle_id'] != cycle_id or inputs['build_id'] != build_id or inputs['independent'] is not True:
        raise ValueError('Android evidence ownership differs')
    # Legacy readers remain permissive about absent old sidecars; the new raw
    # contract must declare every required output, rather than silently degrading.
    if 'independent_format' in inputs or 'intermediate_storage' in inputs:
        validate_outputs(inputs,complete['outputs'])
    from .android_fixed_contract import resolve as resolve_fixed
    fixed = resolve_fixed(store,directory,inputs,complete['outputs'],validated_graphs=validated_graphs)
    index = json.loads((fixed['directory']/'source-index.json').read_bytes())
    from .android_measurability import validate_result
    context = validate_result(store, directory, inputs, index)
    if 'independent_format' in inputs or 'intermediate_storage' in inputs:
        validate_snapshots(index,fixed['outputs'])
    roots = {r['source_root_id'] for r in index['roots'] if r['kind'] == 'main'}
    from .android_raw import load as load_raw
    lines = load_raw(directory/'line-evidence.json',inputs,expected=complete['outputs']['line-evidence.json'])['lines']
    main = {}
    for line in lines:
        if line['source_root_id'] not in roots:
            continue
        key = line['path'],line['line']
        if key in main:
            raise ValueError('ambiguous Android main source')
        main[key] = line
    bindings = main_source_bindings(index)
    compiled = {}
    if (directory/'source-classification.json').exists():
        from ioscoverage.analysis.android.source_classification import verified_lines
        for (root,path,number),reason in verified_lines(json.loads((directory/'source-classification.json').read_bytes()),index,allow_legacy=True).items():
            if root in roots:
                compiled[path,number] = reason
    export = file_identity(directory/'line-evidence.json')
    if export != complete['outputs']['line-evidence.json'] or file_identity(directory/'complete.json') != reference['completion']:
        raise ValueError('Android raw changed during validation')
    export_sha = export['sha256']
    updated_at = json.loads((directory/'summary.json').read_bytes())['completed_at']
    # Keep global duplicate, source/classification and terminal export checks
    # above this reduction, including for rows the current MR cannot query.
    if line_coordinates is not None:
        main = {key:row for key,row in main.items() if key in line_coordinates}
    return dict(build_id=build_id,input_set_sha256=sha,inputs=inputs,
        payload=dict(coverage_engine='jacoco',lines=main,source_bindings=bindings,compiled_exclusions=compiled,
                     measurability=context),
        export_sha256=export_sha,updated_at=updated_at)
