"""One-time conversion of already verified Android facts; never imported by readers."""

import json
from pathlib import Path
import shutil
import tempfile

from ioscoverage.analysis.android.publication import identity, file_identity, write, publish, sync_result
from ioscoverage.analysis.android.inputs import independent_inputs
from ioscoverage.analysis.android.fixed_storage import externalize
from ioscoverage.analysis.android.structure_storage import compress
from ioscoverage.storage import android_raw
from ioscoverage.storage.android_evidence import load
from ioscoverage.storage.android_fixed_contract import resolve as resolve_fixed
from ioscoverage.storage.android_independent_contract import validate_outputs


def reusable_engine(old, current):
    """Reuse only unchanged counter/compiler producers; classification identity may change."""
    fields = ('jacoco_version', 'policy', 'jars', 'sources', 'java_sha256', 'java_release_sha256', 'engine_profile')
    if any(old.get(key) != current.get(key) for key in fields): return False
    producers = ('lines.py', 'origins.py', 'smap.py', 'source_classification.py', 'structure.py', 'structure_storage.py')
    return all(old.get('policy_sources', {}).get(key) is not None and
               old['policy_sources'][key] == current.get('policy_sources', {}).get(key) for key in producers)


def seed(store, cycle, build, runs, engine, document, reference, candidate, *, database_path):
    """Publish through production raw/fixed/completion writers with original counters.

    The adapter only supplies facts after full old output/dependency validation.
    It cannot run Java, edit an old result or switch a report reference.
    """
    proofs=set()
    loaded = load(store, cycle['id'], candidate,validated_graphs=proofs)
    old = loaded['inputs']
    del loaded
    manifest = json.loads(build['manifest_json'])
    if (not reusable_engine(old['engine'], engine) or old['runs'] != runs
            or old['manifest_sha256'] != build['manifest_sha256']):
        raise ValueError('independent producer or input identity cannot be reused')
    inputs = independent_inputs(engine=engine, cycle=cycle, manifest=manifest,
        manifest_sha256=build['manifest_sha256'], runs=runs, measurability=reference)
    sha = identity(inputs)
    destination = store.analysis_root/'android-build'/cycle['id']/build['id']/sha
    if destination.exists():
        complete = file_identity(destination/'complete.json')
        load(store,cycle['id'],dict(build_id=build['id'],input_set_sha256=sha,completion=complete))
        sync_result(destination)
        return dict(build_id=build['id'],input_set_sha256=sha,completion=complete)
    original = store.analysis_root/'android-build'/cycle['id']/build['id']/candidate['input_set_sha256']
    old_complete = store._load_json(original/'complete.json')
    fixed = resolve_fixed(store,original,old,old_complete['outputs'],validated_graphs=proofs)
    parent = store.analysis_root/'.measurability-migration-staging'
    parent.mkdir(exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix='independent-',dir=parent))
    # Both local legacy roles and shared fixed roles were proven by load/resolve.
    for name, descriptor in fixed['outputs'].items():
        source, target = fixed['directory']/name, staging/name
        target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copyfile(source,target)
        if file_identity(target) != descriptor:
            raise ValueError('fixed evidence changed while copying')
    graph = staging/'engine/method-structure.tsv'
    if graph.is_file(): compress(graph)
    write(staging/'inputs.json',inputs)
    write(staging/'measurability.json',document)
    classification = store._load_json(original/'source-classification.json')
    from ioscoverage.analysis.android.source_classification import verified_lines
    index = store._load_json(staging/'source-index.json')
    verified_lines(classification,index)
    write(staging/'source-classification.json',classification)
    raw = android_raw.load(original/'line-evidence.json',old,expected=old_complete['outputs']['line-evidence.json'])
    android_raw.write(staging/'line-evidence.json',inputs,raw)
    summary = store._load_json(original/'summary.json')
    summary = {**summary,'cycle_input_set_sha256':sha}
    write(staging/'summary.json',summary)
    command = dict(label='reuse_completed_independent', source_completion=candidate['completion'])
    old_commands = []
    if 'commands.json' in old_complete['outputs']:
        commands = original/'commands.json'
        if commands.stat().st_size > 128 * 1024 * 1024 or file_identity(commands) != old_complete['outputs']['commands.json']:
            raise ValueError('reused command receipt differs')
        old_commands = json.loads(commands.read_bytes())
        if not isinstance(old_commands,list) or any(not isinstance(row,dict) for row in old_commands):
            raise ValueError('reused command receipts must be an array of objects')
    receipt = next((c['merged_exec'] for c in reversed(old_commands) if c.get('merged_exec')),None)
    if receipt is None and 'engine/merged.exec' in old_complete['outputs']:
        receipt = old_complete['outputs']['engine/merged.exec']
    if receipt is None:
        raise ValueError('reused independent lacks the durable merged exec receipt')
    command['merged_exec'] = receipt
    write(staging/'commands.json',[command])
    externalize(store,staging,inputs)
    validate_outputs(inputs,{p.relative_to(staging).as_posix():None for p in staging.rglob('*') if p.is_file()})
    publish(staging,destination,'cycle_input_set_sha256',sha,evidence_database=database_path)
    result = dict(build_id=build['id'],input_set_sha256=sha,completion=file_identity(destination/'complete.json'))
    load(store,cycle['id'],result)
    return result
