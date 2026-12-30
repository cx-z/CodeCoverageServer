"""Offline, additive reindex of completion-verified scope contexts after a code move."""

import argparse
import collections
import json
import re

from ioscoverage.storage.android_source_scope import _hash, COMMIT
from pathlib import Path
from zipfile import ZipFile

from ioscoverage.analysis.android.measurability import policy_identity, validate
from ioscoverage.analysis.android.publication import encoded, file_identity, identity
from ioscoverage.lifecycle.runtime_lock import RuntimeProcessLock
from ioscoverage.projects import ProjectRegistry
from ioscoverage.runtime import RuntimePaths
from ioscoverage.storage import android_measurability as contexts
from ioscoverage.storage.database import readonly_database


def exact(path, expected):
    if path.resolve() != path or path.read_bytes() != expected:
        raise ValueError('immutable bytes differ')


def active_cycles(db):
    # Discovery keys are Cycle-wide. A second live round must not cause
    # duplicate publications, nor should an archived round mask a live one.
    return db.execute("""SELECT DISTINCT c.id, c.project FROM coverage_cycles c
        JOIN cycle_rounds r ON r.cycle_id=c.id JOIN project_platforms p ON p.project=c.project
        WHERE p.platform='android' AND r.lifecycle!='archived' ORDER BY c.id""").fetchall()


def checked_ref(root, cycle, path):
    if path.resolve() != path or not path.is_file() or path.stat().st_size > 4096:
        raise ValueError('unsafe discovery reference')
    ref = json.loads(path.read_bytes())
    doc, verified = contexts._read_context(root, cycle, ref['context_sha256'])
    exact(path, encoded(verified)+b'\n')
    return doc


def head_path(root, cycle, doc, policy):
    key = [doc['project'], doc['git_sha'], doc['configuration_sha256'], policy]
    return contexts._reference_path(root, cycle, 'heads', [identity(key), identity(doc['variant'])])


def head_plan(paths, registry, source_policy):
    root = paths.analysis_dir
    with readonly_database(paths.database) as db:
        cycles = active_cycles(db)
        manifests = {(r['cycle_id'], r['manifest_sha256']): json.loads(r['manifest_json'])
                     for r in db.execute("SELECT * FROM builds WHERE platform='android'")}
    planned, present = {}, {}
    target = policy_identity()
    for row in cycles:
        cycle = row['id']
        definition = registry.require(row['project'])
        config = contexts.rules_identity(definition.coverage_classification)
        directory = root/'android-measurability'/cycle/'heads'
        if directory.resolve() != directory:
            raise ValueError('unsafe head directory')
        if not directory.exists():
            continue
        for group in sorted(directory.iterdir()):
            _hash(group.name)
            if group.is_symlink() or not group.is_dir():
                raise ValueError('invalid head discovery directory')
            for path in sorted(group.iterdir()):
                if re.fullmatch(r'\.reference-[0-9a-f]{32}', path.name) and path.is_file() and not path.is_symlink():
                    continue  # unpublished crash residue
                doc = checked_ref(root, cycle, path)
                policy = doc['classifier_sha256']
                _hash(doc['git_sha'], COMMIT)
                if (doc['project'] != row['project'] or not isinstance(doc['variant'], str)
                        or not doc['variant'] or path != head_path(root, cycle, doc, policy)):
                    raise ValueError('head discovery identity differs')
                if policy not in (source_policy, target):
                    continue
                if doc['configuration_sha256'] != config:
                    raise ValueError('head project rules differ')
                scope = doc['scope']
                if doc['manifest_sha256'] is None:
                    if scope is None or scope['compiler_inputs'] or scope['application_id'] not in definition.allowed_application_ids:
                        raise ValueError('invalid model-only context')
                else:
                    manifest = manifests[cycle, doc['manifest_sha256']]
                    if (identity(manifest) != doc['manifest_sha256'] or manifest['cycle_id'] != cycle
                            or any(doc[k] != manifest[k] for k in ('git_sha', 'variant'))
                            or (scope and scope['application_id'] != manifest['application_id'])):
                        raise ValueError('head Build binding differs')
                if policy == source_policy:
                    dest = head_path(root, cycle, doc, target)
                    planned[dest] = (cycle, dict(doc, classifier_sha256=target))
                if policy == target:
                    present[path] = (cycle, doc)
    if any(planned.get(path) != value for path, value in present.items()):
        raise ValueError('conflicting target head discovery')
    return planned, present


def inventory(paths, registry, source_policy):
    """Build the whole plan before publishing. Never derive missing scope from a checkout."""
    root = paths.analysis_dir
    with readonly_database(paths.database) as db:
        builds = db.execute("""SELECT b.*,c.project FROM builds b JOIN coverage_cycles c ON c.id=b.cycle_id
            JOIN cycle_rounds r ON r.cycle_id=b.cycle_id AND r.round_number=b.round_number
            WHERE b.platform='android' AND r.lifecycle!='archived' ORDER BY b.id""").fetchall()
        runs = db.execute("""SELECT u.* FROM runs u JOIN cycle_rounds r
            ON u.cycle_id=r.cycle_id AND u.round_number=r.round_number
            WHERE u.schema_version=2 AND r.lifecycle!='archived' ORDER BY u.id""").fetchall()
    pending = collections.Counter()
    objects = []
    _hash(source_policy)
    heads, _ = head_plan(paths, registry, source_policy)
    for row in runs:
        base = paths.data_dir/'cycles'/row['cycle_id']/'runs'/row['id']
        meta = json.loads(row['metadata_json'])
        exact(base/'metadata.json', encoded(meta)+b'\n')
        exact(base/'upload.sha256', (row['payload_sha256']+'\n').encode())
        if (identity(meta) != row['metadata_sha256'] or meta['build_id'] != row['build_id']
                or meta['run_id'] != row['id'] or meta['cycle_id'] != row['cycle_id']
                or file_identity(base/'payload.exec') != dict(size=row['payload_size'], sha256=row['payload_sha256'])):
            raise ValueError('Run evidence differs')
        if row['state'] == 'pending_build':
            pending[row['build_id']] += 1
    for row in builds:
        cycle, build = row['cycle_id'], row['id']
        base = paths.data_dir/'cycles'/cycle/'builds'/build
        manifest = json.loads(row['manifest_json'])
        exact(base/'manifest.json', encoded(manifest)+b'\n')
        if (row['artifact_state'] != 'ready' or identity(manifest) != row['manifest_sha256']
                or manifest['build_id'] != build or manifest['cycle_id'] != cycle):
            raise ValueError('Build identity differs')
        for role, name in [('apk','app.apk'), ('analysis_bundle','analysis_bundle.zip')]:
            desc = manifest['artifacts'][role]
            if desc != dict(filename=name, **file_identity(base/'artifacts'/name)):
                raise ValueError('Build artifact differs')
        project = registry.require(row['project'])
        rules = project.coverage_classification
        config = contexts.rules_identity(rules)
        old = contexts._reference_path(root, cycle, 'builds',
                                       [identity(build), identity([config,source_policy])])
        ref = json.loads(old.read_bytes())
        facts = dict(project=row['project'], git_sha=manifest['git_sha'], variant=manifest['variant'],
                     manifest_sha256=row['manifest_sha256'])
        doc = contexts.load_context(root, cycle, ref, **facts)
        if doc['classifier_sha256'] != source_policy or doc['configuration_sha256'] != config:
            raise ValueError('source policy or project rules differ')
        with ZipFile(base/'artifacts/analysis_bundle.zip') as bundle:
            index = json.loads(bundle.read('source-index.json'))
            if 'source-scope.json' in bundle.namelist() and json.loads(bundle.read('source-scope.json')) != doc['scope']:
                raise ValueError('scope conflicts with original bundle')
            validate(doc, **facts, source_index=index)
        new = dict(doc, classifier_sha256=policy_identity())
        objects.append((cycle,build,rules,new))
    return objects, heads, dict(builds=len(builds), runs=len(runs), pending=pending,
                                source=source_policy, target=policy_identity(), heads=len(heads))


def refresh(paths, source_policy, apply=False):
    registry = ProjectRegistry.load(paths.projects_file)
    objects, heads, summary = inventory(paths, registry, source_policy)
    if apply:
        for cycle,build,rules,document in objects:
            ref = contexts.publish_context(paths.analysis_dir,cycle,document)
            contexts.bind_build(paths.analysis_dir,cycle,build,rules,ref)
            restored, actual = contexts.build_context(paths.analysis_dir,cycle,build,rules,
                **{k:document[k] for k in ('project','git_sha','variant','manifest_sha256')})
            if restored != document or actual != ref:
                raise ValueError('Build read-back failed')
        for path,(cycle,document) in heads.items():
            ref = contexts.publish_context(paths.analysis_dir,cycle,document)
            contexts._publish_reference(path,ref)
            exact(path,encoded(ref)+b'\n')
        planned, present = head_plan(paths, registry, source_policy)
        if heads != planned or heads != present:
            raise ValueError('head publication set differs')
        for path, (cycle, document) in heads.items():
            rules = registry.require(document['project']).coverage_classification
            facts = {k: document[k] for k in ('project', 'git_sha', 'variant')}
            ref = contexts.head_reference(paths.analysis_dir, cycle, rules=rules, **facts)
            if contexts.head_context(paths.analysis_dir, cycle, ref, rules=rules, **facts) != document:
                raise ValueError('head read-back failed')
        contexts.validate_active_contexts(paths,registry)
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime', type=Path, required=True)
    parser.add_argument('--source-policy', required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    if not args.runtime.is_absolute() or args.runtime.resolve() != args.runtime:
        parser.error('use a canonical absolute runtime path')
    paths = RuntimePaths.from_root(args.runtime)
    with RuntimeProcessLock(paths.server_lock):
        print(json.dumps(refresh(paths,args.source_policy,args.apply),sort_keys=True))
