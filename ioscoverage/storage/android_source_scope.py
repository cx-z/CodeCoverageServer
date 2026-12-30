"""Strict fixed-source build-scope wire contract; never executes build tools."""

import hashlib
import json
import re

from ioscoverage.coverage_classification import _path

FORMAT = 'android-source-scope/1'
MAX_BYTES = 16 * 1024 * 1024
MAX_COMPONENTS = 1024
MAX_FILES = 100000
HASH = re.compile(r'[0-9a-f]{64}')
COMMIT = re.compile(r'[0-9a-f]{40}')
ROLES = frozenset({'app_source', 'instrumentation_test', 'unit_test',
                   'build_logic', 'other_variant', 'host_tool'})


def _text(value, maximum=255):
    if not isinstance(value, str) or not value or len(value) > maximum or any(ord(c) < 32 for c in value):
        raise ValueError('invalid Android scope text')
    return value


def _hash(value, pattern=HASH):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ValueError('invalid Android scope digest')
    return value


def canonical(document):
    """Use the same UTF-8 canonical bytes as existing immutable Android outputs."""
    return json.dumps(document, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()


def validate(document, *, git_sha, app_module=None, variant=None, application_id=None, toolchain=None,
             repository=None, source_index=None):
    """Bind scope facts to an exact target, with explicit limits and completeness.

    Repository validation checks main-root files against immutable regular Git
    blobs. Embedded files stay in the authenticated builder boundary and, when
    they are compiler inputs, are additionally rebound to the bundle index.
    Model files are not claims that a compiler actually executed.
    """
    fields = {'format', 'schema_version', 'git_sha', 'app_module', 'variant', 'application_id', 'toolchain',
              'exporter', 'app_inputs_complete', 'limitations', 'roots', 'components', 'compiler_inputs'}
    if not isinstance(document, dict) or set(document) != fields:
        raise ValueError('invalid Android scope fields; upgrade the build exporter')
    if (type(document['schema_version']) is not int or document['schema_version'] != 1
            or document['format'] != FORMAT or _hash(document['git_sha'], COMMIT) != git_sha):
        raise ValueError('Android scope target differs')
    _text(document['app_module']); _text(document['variant'])
    if not re.fullmatch(r'(?::[A-Za-z0-9_-]+)+',document['app_module']) or not re.fullmatch(r'debug|[A-Za-z][A-Za-z0-9]*Debug',document['variant']):
        raise ValueError('Android source scope requires a supported full Debug variant and app module')
    _text(document['application_id'])
    if application_id is not None and document['application_id']!=application_id:
        raise ValueError('Android scope application identity differs')
    if app_module is not None and document['app_module'] != app_module:
        raise ValueError('Android scope app module differs')
    if variant is not None and document['variant'] != variant:
        raise ValueError('Android scope variant differs')
    chain = document['toolchain']
    if not isinstance(chain, dict) or set(chain) != {'agp', 'gradle', 'kotlin', 'jdk'}:
        raise ValueError('invalid Android scope toolchain')
    for value in chain.values(): _text(value)
    if toolchain is not None and chain != toolchain:
        raise ValueError('Android scope toolchain differs')
    exporter = document['exporter']
    if not isinstance(exporter, dict) or set(exporter) != {'init_sha256', 'normalizer_sha256'}:
        raise ValueError('invalid Android scope exporter')
    for value in exporter.values(): _hash(value)
    if type(document['app_inputs_complete']) is not bool:
        raise ValueError('invalid Android scope completeness')
    limitations = document['limitations']
    if not isinstance(limitations, list) or len(limitations) > MAX_COMPONENTS:
        raise ValueError('invalid Android scope limitations')
    for limitation in limitations: _text(limitation)
    if document['app_inputs_complete'] and limitations:
        raise ValueError('complete Android scope has limitations')
    roots, components = document['roots'], document['components']
    if not isinstance(roots, list) or not roots or len(roots) > MAX_COMPONENTS:
        raise ValueError('invalid Android scope roots')
    root_index, main = {}, []
    for root in roots:
        if not isinstance(root, dict) or set(root) != {'source_root_id', 'kind', 'commit'}:
            raise ValueError('invalid Android scope root')
        key = _text(root['source_root_id'], 128)
        _hash(root['commit'], COMMIT)
        if key in root_index or root['kind'] not in ('main', 'embedded'):
            raise ValueError('duplicate or invalid Android scope root')
        if root['kind'] == 'main':
            main.append(key)
            if root['commit'] != git_sha: raise ValueError('Android scope root commit differs')
        root_index[key] = root
    if len(main) != 1:
        raise ValueError('Android scope needs one main Git root')
    if not isinstance(components, list) or not components or len(components) > MAX_COMPONENTS:
        raise ValueError('invalid Android scope components')
    seen, files, app_roots, target_app = set(), {}, set(), False
    for component in components:
        fields = {'module_id', 'source_root_id', 'commit', 'name', 'variant', 'role', 'source_sets', 'files'}
        if not isinstance(component, dict) or set(component) != fields:
            raise ValueError('invalid Android scope component')
        for field in ('module_id', 'name', 'variant'): _text(component[field])
        key = component['module_id'], component['name']
        root = root_index[component['source_root_id']]
        if key in seen or component['commit'] != root['commit'] or component['role'] not in ROLES:
            raise ValueError('Android scope component ownership differs')
        seen.add(key)
        if component['role'] == 'app_source' and component['module_id'] == document['app_module'] and component['variant'] == document['variant']:
            target_app = True
        source_sets = component['source_sets']
        if not isinstance(source_sets, list) or len(source_sets) > MAX_COMPONENTS:
            raise ValueError('invalid Android source sets')
        names, effective = set(), set()
        for source_set in source_sets:
            if not isinstance(source_set, dict) or set(source_set) != {'name', 'roots'}:
                raise ValueError('invalid Android source set')
            name = _text(source_set['name'])
            if name in names or not isinstance(source_set['roots'], list) or len(source_set['roots']) > MAX_COMPONENTS:
                raise ValueError('duplicate or invalid Android source set')
            names.add(name)
            for path in source_set['roots']:
                path = _path(path, allow_root=True)
                effective.add(path)
                if component['role'] == 'app_source':
                    app_roots.add((component['source_root_id'], path))
        source_files = component['files']
        if not isinstance(source_files, list) or len(source_files) > MAX_FILES:
            raise ValueError('invalid Android component files')
        coordinates = set()
        for source in source_files:
            if not isinstance(source, dict) or set(source) != {'path', 'sha256'}:
                raise ValueError('invalid Android scope file')
            path, digest = _path(source['path']), _hash(source['sha256'])
            if path in coordinates or not any(p == '.' or path == p or path.startswith(p + '/') for p in effective):
                raise ValueError('Android scope file is outside its source sets')
            coordinates.add(path)
            coordinate = component['source_root_id'], path
            prior = files.get(coordinate)
            if prior is not None and prior != digest:
                raise ValueError('Android scope source digest conflict')
            files[coordinate] = digest
    if len(files) > MAX_FILES:
        raise ValueError('Android scope file limit exceeded')
    if document['app_inputs_complete'] and not target_app:
        raise ValueError('complete Android scope lacks the target App component')
    inputs = document['compiler_inputs']
    if not isinstance(inputs, list) or len(inputs) > MAX_FILES:
        raise ValueError('invalid Android observed compiler inputs')
    input_seen = set()
    source_map = {(s['source_root_id'], s['path']): s for s in (source_index or {}).get('files', [])}
    index_roots={r['source_root_id']:r for r in (source_index or {}).get('roots',[])}
    for root_id,root in root_index.items():
        if root_id in index_roots and any(index_roots[root_id].get(k)!=root[k] for k in ('kind','commit')):
            raise ValueError('Android scope root differs from the compiler source index')
    for item in inputs:
        if not isinstance(item, dict) or set(item) != {'source_root_id', 'module_id', 'path', 'sha256'}:
            raise ValueError('invalid Android compiler input')
        key = _text(item['source_root_id'], 128), _path(item['path'])
        _text(item['module_id']); _hash(item['sha256'])
        if key in input_seen:
            raise ValueError('duplicate Android compiler input')
        input_seen.add(key)
        if source_index is not None:
            source = source_map[key]
            if source['sha256'] != item['sha256'] or source['module_id'] != item['module_id']:
                raise ValueError('Android observed compiler source differs')
            if document['app_inputs_complete'] and index_roots[key[0]]['kind']!='generated' and not any(
                c['role']=='app_source' and c['source_root_id']==key[0] and c['module_id']==item['module_id'] and
                any(p=='.' or key[1]==p or key[1].startswith(p+'/') for s in c['source_sets'] for p in s['roots'])
                for c in components):
                raise ValueError('complete Android scope omits an observed App module input')
    if source_index is not None and input_seen != set(source_map):
        raise ValueError('Android compiler inventory is incomplete')
    if repository is not None:
        # ls-tree avoids following a Git symlink or descending into a gitlink.
        for (root, path), expected in files.items():
            if root not in main: continue
            tree = repository._run(['--literal-pathspecs', 'ls-tree', '-z', git_sha, '--', path]).stdout
            if not tree.startswith(('100644 blob ', '100755 blob ')):
                raise ValueError('Android scope source is not a regular Git file')
            if hashlib.sha256(repository.source_bytes(git_sha, path)).hexdigest() != expected:
                raise ValueError('Android scope source SHA differs')
    if len(canonical(document)) > MAX_BYTES:
        raise ValueError('Android scope exceeds 16 MiB')
    return document
