"""Versioned independent output duties, shared by readers and selection proofs."""


FORMAT = 'android-independent-raw/1'
INTERMEDIATE_STORAGE = 'android-consumed-intermediates/1'
TRIMMED_INTERMEDIATE_STORAGE = 'android-consumed-intermediates/2'
MERGED_EXEC = 'engine/merged.exec'
CONSUMED_OUTPUTS = frozenset(('engine/method-lines.tsv', 'engine/jacoco.xml'))
RAW_OUTPUTS = frozenset(('inputs.json', 'summary.json', 'line-evidence.json',
    'source-classification.json', 'source-index.json', 'class-index.json',
    'build-chain.json', 'engine/class-metadata.tsv'))
LEGACY_OUTPUTS = RAW_OUTPUTS | {'formal-line-evidence.json', 'cumulative-line-coverage.json'}


def required_outputs(inputs):
    """Absent format means legacy full output; unknown contracts cannot prove reuse."""
    if 'independent_format' in inputs and inputs['independent_format'] != FORMAT:
        raise ValueError('unsupported Android independent format')
    from .android_raw import policy
    policy(inputs)
    required = RAW_OUTPUTS if 'independent_format' in inputs else LEGACY_OUTPUTS
    if 'measurability' in inputs:
        required = required | {'measurability.json'}
    if 'intermediate_storage' in inputs:
        storage = inputs['intermediate_storage']
        if storage == INTERMEDIATE_STORAGE:
            required = required | {MERGED_EXEC}
        elif storage != TRIMMED_INTERMEDIATE_STORAGE:
            raise ValueError('unsupported Android intermediate storage')
    if 'fixed_storage' in inputs:
        from .android_fixed_contract import FORMAT as FIXED_FORMAT,FIXED_OUTPUTS,REFERENCE
        if inputs['fixed_storage'] != FIXED_FORMAT or inputs.get('independent_format') != FORMAT:
            raise ValueError('unsupported Android independent fixed storage')
        required = (required-FIXED_OUTPUTS) | {REFERENCE,'commands.json'}
    return required


def validate_intermediates(inputs, outputs):
    """An explicit consumed policy forbids mirrors; absence preserves old duties."""
    if 'intermediate_storage' not in inputs:
        return
    storage = inputs['intermediate_storage']
    if storage not in (INTERMEDIATE_STORAGE, TRIMMED_INTERMEDIATE_STORAGE):
        raise ValueError('unsupported Android intermediate storage')
    if CONSUMED_OUTPUTS & outputs.keys() or (MERGED_EXEC in outputs) != (storage == INTERMEDIATE_STORAGE):
        raise ValueError('invalid Android consumed intermediate outputs')


def validate_outputs(inputs, outputs):
    """Require raw duties and reject presentation output under the new contract."""
    if not required_outputs(inputs) <= outputs.keys():
        raise ValueError('incomplete Android independent outputs')
    validate_intermediates(inputs, outputs)
    from .android_source_projection import validate_outputs as validate_projection_outputs
    validate_projection_outputs(inputs,outputs,supported=False)
    if inputs.get('independent_format') == FORMAT and any(
            name in ('formal-line-evidence.json', 'formal-evidence-delta.json', 'cumulative-line-coverage.json')
            or name.startswith('build-source-files/') for name in outputs):
        raise ValueError('unexpected Android independent presentation output')
    if 'fixed_storage' in inputs:
        from .android_fixed_contract import is_fixed_output
        if any(is_fixed_output(n) for n in outputs):
            raise ValueError('unexpected Android independent fixed mirror')
        return
    graph = set(outputs) & {'engine/method-structure.tsv',
        'engine/method-structure.tsv.gz','engine/method-structure.tsv.storage.json'}
    if graph not in ({'engine/method-structure.tsv'},
            {'engine/method-structure.tsv.gz','engine/method-structure.tsv.storage.json'}):
        raise ValueError('incomplete Android independent graph')


def validate_snapshots(index, outputs):
    """Every frozen source needed by history must belong to the completion set."""
    if any('source-snapshots/'+source['sha256'] not in outputs for source in index['files']):
        raise ValueError('incomplete Android independent source snapshots')
