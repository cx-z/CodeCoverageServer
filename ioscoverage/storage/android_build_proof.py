"""Receipt-only consistency checks on the bounded, validated public AGP export."""

from collections import defaultdict

from ioscoverage.android_materials.jvm_package import declared_package
from ioscoverage.analysis.android.publication import identity


PROFILE = 'jacoco-0.8.16-asm-bounds-v1'
CORE = 'd1eec31ff85aec2ebf5dcb1dc2f21ae47be1abb7c38cbc1778e68f7c701059e9'


def validate_producer(chain, classes, sources, read):
    """Recheck assertions that otherwise survive a caller recomputing ZIP digests."""
    if (chain['schema_version'], classes['schema_version'], sources['schema_version']) != (3, 2, 2):
        raise ValueError('unsupported first registration contract')
    proof = chain['pipeline']
    plugins = proof['plugins']
    profile = [p for p in plugins if p['type'].startswith('coverage-engine-profile:')]
    installation = [p for p in plugins if p['type'].startswith('coverage-engine-installation:')]
    if profile != [dict(type='coverage-engine-profile:'+PROFILE,
                        filename='org.jacoco.core-0.8.16-asm-bounds-v1.jar', sha256=CORE)]:
        raise ValueError('unexpected instrumentation profile')
    if (len(installation) != 1 or installation[0]['type'] != 'coverage-engine-installation:'+PROFILE
            or installation[0]['filename'] != 'engine.json' or not installation[0]['sha256']):
        raise ValueError('missing inventory provenance')
    transform = 'public-scoped-classes:' + identity(plugins)
    packages = {}
    aliases = defaultdict(set)
    for artifact in proof['artifacts']:
        if artifact['namespace']:
            aliases[artifact['namespace']].add(artifact['component'])
    paths = {(s['source_root_id'], s['path']): s for s in sources['files']}
    owners = {m['module_id']: m for m in proof['modules']}
    roots = {r['source_root_id']: r for r in sources['roots']}
    indexed = {c['name']: c for c in classes['classes']}
    for item in classes['classes']:
        name = item['name']
        steps = chain['transforms'].get(name)
        if item['compiler_sha256'] != item['sha256']:
            # The public endpoint binds the complete plugin list. Intermediate
            # stages must name a declared, digest-bearing plugin or this endpoint.
            from ioscoverage.android_materials import SHA256_PATTERN
            before = item['compiler_sha256']
            for step in steps or ():
                stage = step['transform']
                if (step['before'] != before or not SHA256_PATTERN.fullmatch(step['after'])
                        or (stage != transform and not any(stage == p['type'] and p['sha256']
                            and not stage.startswith('coverage-engine-') for p in plugins))):
                    raise ValueError('transform proof differs')
                before = step['after']
            if before != item['sha256'] or steps[-1]['transform'] != transform:
                raise ValueError('transform endpoint differs')
        elif name in chain['transforms']:
            raise ValueError('unexpected transform')
        module = item['module_id']
        origins = item['artifact_origins']
        if module.startswith('external:') and not module.startswith('external:shared-class:'):
            owner = module[len('external:'):]
            if item['source_status'] == 'generated/no_source':
                namespace = name.rpartition('/')[0].replace('/', '.')
                if origins != sorted(aliases[namespace]) or not origins or owner != origins[0]:
                    raise ValueError('resource ownership differs')
            elif origins != [owner]:
                raise ValueError('external component differs')
        if item['source_status'] != 'bound':
            continue
        if origins:
            raise ValueError('compiled source has foreign origins')
        row = paths[item['source_root_id'], item['source_path']]
        owner = row['module_id']
        root = roots[row['source_root_id']]
        if (item['source_module_id'] != owner or owners[owner]['source_root_id'] !=
                root.get('parent_source_root_id', row['source_root_id'])
                or owners[module].get('kind', 'source') != 'source'):
            raise ValueError('source owner differs')
        source = row['archive_path']
        if source not in packages:
            packages[source] = declared_package(row['path'], read(source).decode('utf-8'))
        package = packages[source]
        if module == owner and package == name.rpartition('/')[0].replace('/', '.'):
            continue
        # A self-reference or a cycle of borrowed aliases is not ownership.
        for mapping in item['source_mappings'].values():
            target = indexed.get(mapping['class_name'])
            if (target and target is not item and target['module_id'] == owner
                    and target['source_status'] == 'bound'
                    and target['name'].rpartition('/')[0].replace('/', '.') == package
                    and all(target[k] == mapping[k] == item[k]
                            for k in ('source_root_id', 'source_path', 'source_module_id'))):
                break
        else:
            raise ValueError('source package or module lacks an owning SMAP alias')
