"""Completion-protected Android classification contexts and exact discovery refs."""

import json
import os
from pathlib import Path
import tempfile
import uuid
from itertools import islice

from ioscoverage.analysis.android.publication import (
    identity, file_identity, publish, write, sync_result,
)
from ioscoverage.analysis.android.measurability import validate, policy_identity
from ioscoverage.coverage_classification import project_classification_document

OUTPUT = 'measurability.json'


def rules_identity(rules):
    return identity(project_classification_document(rules))


def _read_context(root, cycle_id, sha):
    from .reports import CoverageReportStore
    store = CoverageReportStore(root, None)
    if not store._is_uuid(cycle_id) or not store._is_sha256(sha):
        raise ValueError('invalid measurability reference')
    directory = root/'android-measurability'/cycle_id/sha
    if directory.resolve()!=directory:
        raise ValueError('unsafe measurability ancestry')
    completion = store._validate_result_directory(directory, 'complete.json', 'context_sha256', sha)
    if set(completion['outputs']) != {OUTPUT}:
        raise ValueError('invalid measurability output set')
    document = store._load_json(directory/OUTPUT)
    if identity(document) != sha:
        raise ValueError('measurability content identity differs')
    validate(document, project=document['project'], git_sha=document['git_sha'], variant=document['variant'],
             manifest_sha256=document['manifest_sha256'])
    return document, dict(context_sha256=sha, completion=file_identity(directory/'complete.json'))


def publish_context(root, cycle_id, document, *, evidence_database=None):
    """Publish the existing full-output completion format without replacing old bytes."""
    from .reports import CoverageReportStore
    root = Path(root)
    if not CoverageReportStore(root, None)._is_uuid(cycle_id):
        raise ValueError('invalid measurability Cycle')
    validate(document, project=document['project'], git_sha=document['git_sha'], variant=document['variant'],
             manifest_sha256=document['manifest_sha256'])
    sha = identity(document)
    parent = root/'android-measurability'/cycle_id
    if parent.resolve()!=parent:
        raise ValueError('unsafe measurability publication ancestry')
    parent.mkdir(parents=True, exist_ok=True)
    destination = parent/sha
    if destination.exists():
        existing, reference = _read_context(root, cycle_id, sha)
        if existing != document:
            raise ValueError('measurability immutable conflict')
        sync_result(destination)
        return reference
    staging = Path(tempfile.mkdtemp(prefix='.staging-', dir=parent))
    write(staging/OUTPUT, document)
    publish(staging, destination, 'context_sha256', sha, evidence_database=evidence_database)
    return _read_context(root, cycle_id, sha)[1]


def load_context(root, cycle_id, reference, *, project, git_sha, variant, manifest_sha256=None):
    """Resolve only a caller-frozen reference, preserving missing/corrupt distinction."""
    document, actual = _read_context(root, cycle_id, reference['context_sha256'])
    if actual != reference:
        raise ValueError('measurability completion identity differs')
    validate(document, project=project, git_sha=git_sha, variant=variant, manifest_sha256=manifest_sha256)
    return document


def _reference_path(root, cycle_id, kind, parts):
    from .reports import CoverageReportStore
    store = CoverageReportStore(root, None)
    if not store._is_uuid(cycle_id) or any(not store._is_sha256(p) for p in parts):
        raise ValueError('invalid measurability index identity')
    path = Path(root)/'android-measurability'/cycle_id/kind/Path(*parts[:-1])/(parts[-1]+'.json')
    if path.resolve() != path or any(parent.is_symlink() for parent in (path, *path.parents)):
        raise ValueError('unsafe measurability index')
    return path


def _publish_reference(path, reference, *, database_path=None, replace=False):
    """Bind exact immutable bytes; head discovery replacement shares publication ownership."""
    from ioscoverage.storage.database import sqlite_write_lock
    from contextlib import nullcontext
    from ioscoverage.analysis.android.publication import encoded, sync
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent/('.reference-'+uuid.uuid4().hex)
    write(temporary, reference)
    try:
        with sqlite_write_lock(database_path) if database_path is not None else nullcontext():
            if replace:
                os.replace(temporary, path)
            else:
                try:
                    os.link(temporary, path)
                except FileExistsError:
                    if path.read_bytes() != encoded(reference)+b'\n':
                        raise ValueError('immutable measurability binding conflicts')
        for parent in (path.parent, *path.parent.parents):
            sync(parent)
    finally:
        if temporary.exists(): temporary.unlink()


def bind_build(root, cycle_id, build_id, rules, reference, *, database_path=None):
    """Append a config-specific derived context; original Build bytes stay untouched."""
    from .reports import CoverageReportStore
    if not CoverageReportStore(root, None)._is_uuid(build_id):
        raise ValueError('invalid measurability Build')
    document,_ = _read_context(root,cycle_id,reference['context_sha256'])
    if document['classifier_sha256']!=policy_identity(): raise ValueError('Build context policy is stale')
    path = _reference_path(root, cycle_id, 'builds', [identity(build_id), identity([rules_identity(rules),policy_identity()])])
    _publish_reference(path, reference, database_path=database_path)


def build_context(root, cycle_id, build_id, rules, *, project, git_sha, variant, manifest_sha256):
    """Required new-format lookup, shared by new registrations and migrated Builds."""
    path = _reference_path(root, cycle_id, 'builds', [identity(build_id), identity([rules_identity(rules),policy_identity()])])
    if not path.is_file() or path.stat().st_size > 4096:
        raise ValueError('Android measurability context is missing; run the offline migration')
    reference = json.loads(path.read_bytes())
    document = load_context(root, cycle_id, reference, project=project, git_sha=git_sha,
                            variant=variant, manifest_sha256=manifest_sha256)
    if document['configuration_sha256'] != rules_identity(rules):
        raise ValueError('Android measurability configuration differs')
    return document, reference


def publish_head(root, cycle_id, document, reference, *, database_path=None):
    """Index a fixed head/variant/config scope; no input identity or generation changes."""
    key = identity([document['project'], document['git_sha'], document['configuration_sha256'],document['classifier_sha256']])
    path = _reference_path(root, cycle_id, 'heads', [key, identity(document['variant'])])
    _publish_reference(path, reference, database_path=database_path, replace=True)


def head_reference(root, cycle_id, *, project, git_sha, variant=None, rules=()):
    """Snapshot bounded discovery metadata for the existing MR input/cache key."""
    key = identity([project, git_sha, rules_identity(rules),policy_identity()])
    path = _reference_path(root, cycle_id, 'heads', [key, identity(variant)])
    if variant is None:
        directory = path.parent
        if not directory.exists(): return None
        choices = list(islice(directory.glob('*.json'), 2))
        if len(choices) != 1: return None  # An ambiguous target variant grants no exclusion.
        path = choices[0]
    if not path.exists():
        return None
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
        raise ValueError('invalid Android head scope reference')
    result = json.loads(path.read_bytes())
    if not isinstance(result, dict) or set(result) != {'context_sha256', 'completion'}:
        raise ValueError('invalid Android head scope reference')
    return result


def head_context(root, cycle_id, reference, *, project, git_sha, variant=None, rules=()):
    """Verify a cold owner's frozen discovery without borrowing compilation authority."""
    if reference is None:
        return None
    document, actual = _read_context(root, cycle_id, reference['context_sha256'])
    if actual != reference or document['configuration_sha256'] != rules_identity(rules):
        raise ValueError('Android head scope identity differs')
    validate(document, project=project, git_sha=git_sha, variant=variant or document['variant'],
             manifest_sha256=document['manifest_sha256'])
    return document


def receipt_context(manifest, definition, chain, classes, index, scope, read):
    """First registration only. Use the checked archive while it is open."""
    from .common import CoverageStoreError
    from .android_build_proof import validate_producer
    from ioscoverage.analysis.android.measurability import create
    if scope is None:
        raise CoverageStoreError('android_source_scope_required',
            'Upgrade Android build tools and prepare a new Build with source-scope evidence')
    try:
        if type(scope['schema_version']) is not int or scope['schema_version'] != 1:
            raise ValueError('unsupported scope version')
        validate_producer(chain, classes, index, read)
        return create(project=definition.project, git_sha=manifest['git_sha'], variant=manifest['variant'],
            rules=definition.coverage_classification, scope=scope, source_index=index,
            manifest_sha256=identity(manifest))
    except (ValueError, TypeError, KeyError, AttributeError, IndexError) as error:
        raise CoverageStoreError('invalid_android_source_scope', 'Invalid Android producer or source scope') from error


def register_context(root, manifest, definition, document, *, database_path=None):
    reference = publish_context(root, manifest['cycle_id'], document, evidence_database=database_path)
    bind_build(root, manifest['cycle_id'], manifest['build_id'], definition.coverage_classification,
               reference, database_path=database_path)
    publish_head(root, manifest['cycle_id'], document, reference, database_path=database_path)
    return reference


def validate_result(store, directory, inputs, index):
    """Require both local and external context dependencies when a result declares them."""
    if 'measurability' not in inputs:
        return None  # Frozen reports retain their original output contract.
    document = load_context(store.analysis_root, inputs['cycle_id'], inputs['measurability'],
        project=inputs['project'], git_sha=inputs['git_sha'], variant=inputs['variant'],
        manifest_sha256=inputs['manifest_sha256'])
    if store._load_json(directory/OUTPUT) != document:
        raise ValueError('Android local measurability context differs')
    validate(document, project=inputs['project'], git_sha=inputs['git_sha'], variant=inputs['variant'],
        manifest_sha256=inputs['manifest_sha256'], source_index=index)
    return document


def validate_active_contexts(paths, registry):
    """Read-only startup gate; conversion is exclusively an offline operation."""
    import sqlite3
    marker=paths.state_dir/'android-measurability-migration.json'
    if marker.exists():
        if marker.is_symlink() or marker.stat().st_size>4096:
            raise ValueError('invalid Android measurability migration marker')
        if json.loads(marker.read_bytes()).get('status')!='complete':
            raise ValueError('Android measurability migration must verify before startup')
    if not paths.database.exists(): return
    from .database import readonly_database
    with readonly_database(paths.database) as db:
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'builds' not in tables: return
        if 'cycle_rounds' in tables:
            query="SELECT b.*,c.project FROM builds b JOIN coverage_cycles c ON c.id=b.cycle_id JOIN cycle_rounds r ON r.cycle_id=b.cycle_id AND r.round_number=b.round_number WHERE b.platform='android' AND b.artifact_state='ready' AND r.lifecycle<>'archived'"
        elif 'project_platforms' not in tables:
            return  # Pre-Android schemas have no Android context obligation.
        else:
            query="SELECT b.*,c.project FROM builds b JOIN coverage_cycles c ON c.id=b.cycle_id WHERE b.platform='android' AND b.artifact_state='ready'"
        for build in db.execute(query):
            manifest=json.loads(build['manifest_json'])
            definition=registry.require(build['project'])
            build_context(paths.analysis_dir,build['cycle_id'],build['id'],definition.coverage_classification,
                project=build['project'],git_sha=manifest['git_sha'],variant=manifest['variant'],manifest_sha256=build['manifest_sha256'])
