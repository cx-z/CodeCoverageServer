"""Versioned formal-to-current-independent binding; no paths or mutable pointers."""

from ioscoverage.analysis.android.publication import identity
from .android_independent_contract import (FORMAT as INDEPENDENT_FORMAT,RAW_OUTPUTS,
    validate_outputs as validate_independent_outputs,validate_snapshots,validate_intermediates)


FORMAT = 'android-formal-raw-reference/1'
FIXED_FORMAT = 'android-formal-fixed-reference/1'
from .android_fixed_contract import FIXED_OUTPUTS,is_fixed_output
from . import android_source_projection
from .android_formal_evidence import FORMAT as DELTA_FORMAT,FORMATS as DELTA_FORMATS,OUTPUT as DELTA_OUTPUT,LEGACY_OUTPUT


def has_fixed_reference(inputs):
    """Both fixed-reference generations retain the same exact raw/fixed edge."""
    return inputs.get('formal_format') in (FIXED_FORMAT,*DELTA_FORMATS)


def _validate_descriptors(outputs):
    """New physical descriptors have exact fields and JSON types; no coercion.

    None is used only by the private staged inventory before publish constructs
    descriptors. Published inventories first pass the existing physical validator.
    """
    for descriptor in outputs.values():
        if descriptor is None:
            continue
        if (not isinstance(descriptor,dict) or set(descriptor) != {'size','sha256'}
                or type(descriptor['size']) is not int or descriptor['size'] < 0
                or not isinstance(descriptor['sha256'],str) or len(descriptor['sha256']) != 64
                or any(c not in '0123456789abcdef' for c in descriptor['sha256'])):
            raise ValueError('invalid Android formal physical descriptor')


def validate_outputs(inputs, outputs):
    """Keep formal duties explicit while canonical raw lives only in independent."""
    current_inputs(inputs)
    validate_intermediates(inputs, outputs)
    required = set(RAW_OUTPUTS - {'line-evidence.json'}) | {
        'commands.json','cumulative-line-coverage.json'}
    if 'measurability' in inputs:
        required.add('measurability.json')
    compact = inputs['formal_format'] in DELTA_FORMATS
    android_source_projection.validate_outputs(inputs,outputs,supported=compact)
    if compact:
        _validate_descriptors(outputs)
    required.add(DELTA_OUTPUT if compact else LEGACY_OUTPUT)
    if (LEGACY_OUTPUT if compact else DELTA_OUTPUT) in outputs:
        raise ValueError('mixed Android formal evidence representations')
    if has_fixed_reference(inputs):
        required -= FIXED_OUTPUTS
        if any(is_fixed_output(name) for name in outputs):
            raise ValueError('unexpected Android formal fixed-data mirror')
    if not required <= outputs.keys() or 'line-evidence.json' in outputs:
        raise ValueError('incomplete Android formal reference outputs')


def current_inputs(inputs):
    """Derive raw inputs without the reference itself, avoiding identity recursion.

    Absent formal format keeps the historical full/raw-1 recovery formula.
    New formal identities add only format/reference after computing raw identity.
    """
    result = dict(inputs, independent=True, historical_evidence=[])
    if 'formal_format' in inputs or 'current_raw' in inputs:
        if (inputs.get('formal_format') not in (FORMAT,FIXED_FORMAT,*DELTA_FORMATS) or 'current_raw' not in inputs
                or inputs.get('independent_format') != INDEPENDENT_FORMAT
                or inputs.get('independent') is not False):
            raise ValueError('unsupported Android formal raw reference')
        result.pop('formal_format')
        result.pop('current_raw')
    if 'source_projection' in inputs:
        if (inputs.get('formal_format') not in DELTA_FORMATS or 'current_raw' not in inputs
                or inputs['source_projection'] != android_source_projection.FORMAT):
            raise ValueError('unsupported Android Build source projection')
        result.pop('source_projection')
    return result


def resolve(store, inputs, *, full=True, validated_graphs=None):
    """Fully verify the exact raw dependency, including actual Runs/tool/policy.

    The returned completion's export descriptor covers the entire canonical raw
    file. It is never the input hash, completion hash or graph logical hash.
    Writers and offline cleanup verify the complete independent output set.
    Legacy raw-reference reads keep fixed duties local. Fixed-reference reads
    also verify every external fixed role and the logical graph, without running
    selection or validating unrelated independent-only outputs.
    """
    from .android_evidence import file_identity
    expected = current_inputs(inputs)
    ref = inputs['current_raw']
    if (set(ref) != {'build_id', 'input_set_sha256', 'completion', 'export'}
            or ref['build_id'] != expected['build_id']
            or ref['input_set_sha256'] != identity(expected)):
        raise ValueError('Android formal raw ownership differs')
    if inputs['formal_format'] in DELTA_FORMATS:
        _validate_descriptors({key:ref[key] for key in ('completion','export')})
    cycle,build,sha = expected['cycle_id'],ref['build_id'],ref['input_set_sha256']
    if not store._is_uuid(cycle) or not store._is_uuid(build) or not store._is_sha256(sha):
        raise ValueError('invalid Android formal raw identity')
    directory = store.analysis_root/'android-build'/cycle/build/sha
    for path in (store.analysis_root,store.analysis_root/'android-build',directory.parent.parent,directory.parent,directory):
        if path.is_symlink() or not path.is_dir():
            raise ValueError('unsafe Android formal raw ancestry')
    if file_identity(directory/'complete.json') != ref['completion']:
        raise ValueError('Android formal raw completion differs')
    complete = store._load_json(directory/'complete.json')
    if (type(complete.get('schema_version')) is not int or complete['schema_version'] != 1
            or complete.get('status') != 'complete' or complete.get('cycle_input_set_sha256') != sha):
        raise ValueError('incomplete Android formal raw contract')
    outputs = complete['outputs']
    if inputs['formal_format'] in DELTA_FORMATS:
        _validate_descriptors(outputs)
    actual = store._load_json(directory/'inputs.json')
    if (actual != expected or file_identity(directory/'inputs.json') != outputs['inputs.json']
            or outputs['line-evidence.json'] != ref['export']):
        raise ValueError('Android formal raw inputs or export differ')
    validate_independent_outputs(actual,outputs)
    from .android_fixed_contract import resolve as resolve_fixed
    fixed = resolve_fixed(store,directory,actual,outputs,validated_graphs=validated_graphs)
    fixed_directory = fixed['directory']
    fixed_outputs = fixed['outputs']
    from .android_measurability import validate_result
    validate_result(store, directory, actual, store._load_json(fixed_directory/'source-index.json'))
    if full:
        store._validate_result_directory(directory,'complete.json','cycle_input_set_sha256',sha)
        validate_snapshots(store._load_json(fixed_directory/'source-index.json'),fixed_outputs)
    elif file_identity(directory/'line-evidence.json') != ref['export']:
        raise ValueError('Android formal raw export changed')
    if has_fixed_reference(inputs):
        # The physical completion already binds each role's SHA/size. Do not
        # duplicate thousands of descriptors inside formal inputs or follow paths
        # supplied by a caller. Only fixed sibling roles and digest snapshots exist.
        index = store._load_json(fixed_directory/'source-index.json')
        validate_snapshots(index,fixed_outputs)
        snapshots = {'source-snapshots/'+s['sha256'] for s in index['files']}
        roles = set(fixed_outputs)
        if roles - FIXED_OUTPUTS != snapshots:
            raise ValueError('Android fixed snapshot inventory differs')
        for name in roles:
            safe = store._safe_relative_name(name)
            if (fixed_directory/safe).parent.is_symlink():
                raise ValueError('unsafe Android fixed role ancestry')
            if not full and 'fixed_storage' not in actual and file_identity(fixed_directory/safe) != fixed_outputs[name]:
                raise ValueError('Android fixed output changed')
            if name in snapshots and fixed_outputs[name]['sha256'] != name.split('/')[1]:
                raise ValueError('Android fixed source identity differs')
        from ioscoverage.analysis.android.structure_storage import FORMAT as GRAPH_FORMAT,rows
        if 'structure_storage' in actual and (actual['structure_storage'] != GRAPH_FORMAT
                or 'engine/method-structure.tsv' in fixed_outputs):
            raise ValueError('Android fixed graph representation differs')
        # Exhaust the bounded codec, including gzip EOF/CRC and logical SHA/size.
        if 'fixed_storage' not in actual:
            for _ in rows(fixed_directory/'engine/method-structure.tsv'):
                pass
    if 'raw_storage' in actual and inputs['formal_format'] not in DELTA_FORMATS:
        # Expanded formal has no delta decoder to discharge the new raw proof.
        from .android_raw import load as load_raw
        load_raw(directory/'line-evidence.json',actual,expected=ref['export'])
    if file_identity(directory/'complete.json') != ref['completion']:
        raise ValueError('Android formal raw completion changed during validation')
    return dict(directory=directory,inputs=actual,completion=complete,reference=ref,
                fixed_directory=fixed_directory,fixed_outputs=fixed_outputs)


def validate_evidence(store, directory, inputs, *, raw=None, summary=None,
                      source_file_id=None, full_sources=True):
    """Validate the new complete proof entry; legacy expanded duties stay intact.

    Publication/recovery and offline cleanup also verify declared historical
    dependencies with validate_history. Report reads consume frozen decisions,
    rather than rerunning the history algorithm or selecting newer evidence.
    """
    if inputs.get('formal_format') in DELTA_FORMATS:
        from .android_formal_evidence import load
        raw = raw if raw is not None else resolve(store,inputs)
        if 'source_projection' in inputs:
            projection = android_source_projection.SourceProjection(store,directory,inputs,raw,
                summary if summary is not None else store._load_json(directory/'summary.json'),
                file_id=source_file_id,full=full_sources)
            load(store,directory,inputs,raw,observe=projection.observe if projection.checked_files else None)
            return projection.finish()
        load(store,directory,inputs,raw)


def validate_history(store, inputs):
    """Recheck exact historical completions/owners before dependent success.

    This owns no cache. It is used at publication/recovery/offline proof boundaries;
    online identity discovery must never call it.
    """
    if inputs.get('formal_format') not in DELTA_FORMATS:
        return
    from .android_evidence import load,file_identity
    seen = set()
    for ref in inputs['historical_evidence']:
        if (set(ref) != {'build_id','git_sha','input_sha','completion_sha'}
                or not store._is_uuid(ref['build_id']) or ref['build_id'] in seen
                or not store._is_sha256(ref['input_sha']) or not store._is_sha256(ref['completion_sha'])
                or not isinstance(ref['git_sha'],str) or len(ref['git_sha']) != 40
                or any(c not in '0123456789abcdef' for c in ref['git_sha'])):
            raise ValueError('conflicting Android formal historical owner')
        seen.add(ref['build_id'])
        directory = store.analysis_root/'android-build'/inputs['cycle_id']/ref['build_id']/ref['input_sha']
        completion = file_identity(directory/'complete.json')
        if completion['sha256'] != ref['completion_sha']:
            raise ValueError('Android formal historical completion differs')
        historical = load(store,inputs['cycle_id'],dict(build_id=ref['build_id'],
            input_set_sha256=ref['input_sha'],completion=completion))
        if (historical['inputs']['git_sha'] != ref['git_sha']
                or file_identity(directory/'complete.json') != completion):
            raise ValueError('Android formal historical identity changed')
