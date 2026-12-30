"""One deterministic file/physical-line decision mechanism for Android views."""

import hashlib
from pathlib import Path

from ioscoverage.coverage_classification import (
    _path, normalize_project_classification, project_classification_document,
)
from ioscoverage.storage.android_source_scope import canonical, validate as validate_scope
from ioscoverage.analysis.mapping.file_classification import file_fact
from ioscoverage.analysis.mapping.source_non_executable import non_executable_lines

FORMAT = 'android-measurability/1'
REASONS = {'instrumentation_test': 'test_component', 'unit_test': 'test_component',
           'host_tool': 'host_tool', 'build_logic': 'build_configuration',
           'other_variant': 'other_variant'}


def validate_file_fact(fact):
    """Validate frozen public reasons without recomputing a published decision."""
    if fact is None: return
    allowed = {'file_rule': {'non_instrumented_file_type'},
               'component_model': set(REASONS.values()),
               'project_declaration': {'host_tool', 'documentation_tool', 'publishing_configuration', 'build_configuration'}}
    if (not isinstance(fact, dict) or set(fact) != {'reason', 'proof_kind'}
            or not isinstance(fact['proof_kind'], str) or not isinstance(fact['reason'], str)
            or fact['reason'] not in allowed.get(fact['proof_kind'], ())):
        raise ValueError('invalid Android file classification fact')


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def policy_identity():
    """Bind the complete deterministic program, rather than only its entry module."""
    root=Path(__file__).resolve().parents[2]
    paths=('analysis/android/measurability.py','coverage_classification.py',
           'analysis/mapping/file_classification.py','analysis/mapping/source_non_executable.py',
           'analysis/mapping/jvm_source_non_executable.py','analysis/mapping/source_comments.py',
           'analysis/android/source_classification.py','storage/android_source_scope.py',
           'android_materials/android_source_scope.py','android_materials/paths.py',
           'android_materials/jvm_package.py')
    return digest({name:hashlib.sha256((root/name).read_bytes()).hexdigest() for name in paths})


def _contains(parent, child):
    return parent == '.' or child == parent or child.startswith(parent + '/')


def create(*, project, git_sha, variant, rules=(), scope=None, manifest_sha256=None,
           repository=None, source_index=None):
    """Normalize build receipt and migration into the exact same current record.

    A model-only context carries no Build compilation authority. An explicit
    missing model is legitimate unproven scope, not a legacy classifier branch.
    """
    configuration = project_classification_document(rules)
    normalize_project_classification(configuration)
    document = dict(format=FORMAT, project=project, git_sha=git_sha, variant=variant,
                    manifest_sha256=manifest_sha256, scope=scope, configuration=configuration,
                    scope_sha256=digest(scope), configuration_sha256=digest(configuration),
                    classifier_sha256=policy_identity())
    validate(document, project=project, git_sha=git_sha, variant=variant,
             manifest_sha256=manifest_sha256, repository=repository, source_index=source_index)
    return document


def validate(document, *, project, git_sha, variant, manifest_sha256=None,
             repository=None, source_index=None):
    """Validate a bound immutable record; corrupt evidence never becomes empty scope."""
    fields = {'format', 'project', 'git_sha', 'variant', 'manifest_sha256', 'scope',
              'configuration', 'scope_sha256', 'configuration_sha256', 'classifier_sha256'}
    if (not isinstance(document, dict) or set(document) != fields or document['format'] != FORMAT
            or any(document[key] != value for key, value in
                   (('project', project), ('git_sha', git_sha), ('variant', variant),
                    ('manifest_sha256', manifest_sha256)))):
        raise ValueError('Android measurability identity differs')
    configuration = normalize_project_classification(document['configuration'])
    if (configuration != document['configuration'] or digest(configuration) != document['configuration_sha256']
            or digest(document['scope']) != document['scope_sha256']):
        raise ValueError('Android measurability digest differs')
    from ioscoverage.storage.android_source_scope import _hash
    _hash(document['classifier_sha256'])
    scope = document['scope']
    app_roots, inputs = [], []
    main_roots = set()
    if scope is not None:
        validate_scope(scope, git_sha=git_sha, variant=variant, repository=repository,
                       source_index=source_index)
        main_roots = {r['source_root_id'] for r in scope['roots'] if r['kind'] == 'main'}
        for component in scope['components']:
            if component['role'] == 'app_source' and component['source_root_id'] in main_roots:
                app_roots.extend(path for source_set in component['source_sets'] for path in source_set['roots'])
        inputs = [i['path'] for i in scope['compiler_inputs'] if i['source_root_id'] in main_roots]
    if source_index is not None:
        main = {r['source_root_id'] for r in source_index['roots'] if r['kind'] == 'main'}
        inputs.extend(s['path'] for s in source_index['files'] if s['source_root_id'] in main)
    for rule in configuration['non_app_paths']:
        path = rule['path']
        if (any(_contains(root, path) or (rule['match'] == 'directory' and _contains(path, root)) for root in app_roots)
                or any((p == path if rule['match'] == 'file' else _contains(path, p)) for p in inputs)):
            raise ValueError('project non-App role conflicts with App input: ' + path)
        if repository is not None:
            entry = repository._run(['--literal-pathspecs', 'ls-tree', '-z', git_sha, '--', path]).stdout
            if entry and not entry.startswith(('100644 blob ', '100755 blob ', '040000 tree ')):
                raise ValueError('project role targets a symlink or gitlink: ' + path)
            if entry and (entry.startswith('040000 tree ') != (rule['match']=='directory')):
                raise ValueError('project role file/directory kind differs: ' + path)
    return document


class Classifier:
    """Request-owned fixed context; root/path facts are indexed once per snapshot."""

    def __init__(self, document=None):
        if document is not None and document['classifier_sha256']!=policy_identity():
            raise ValueError('classification context requires explicit current-policy derivation')
        self.document = document
        self.rules = tuple((r['path'], r['match'], r['role']) for r in document['configuration']['non_app_paths']) if document is not None else ()
        scope = document['scope'] if document is not None else None
        self.complete = scope is not None and scope['app_inputs_complete']
        self.main_root=next((r['source_root_id'] for r in scope['roots'] if r['kind']=='main'),None) if scope is not None else None
        self.files, self.app_roots, self.app_inputs = {}, {}, set()
        if scope is not None:
            for component in scope['components']:
                root = component['source_root_id']
                if component['role'] == 'app_source':
                    self.app_roots.setdefault(root, set()).update(
                        p for source_set in component['source_sets'] for p in source_set['roots'])
                for source in component['files']:
                    self.files.setdefault((root, source['path']), []).append(
                        (source['sha256'], component['role'], component['module_id']))
            self.app_inputs.update((i['source_root_id'], i['path']) for i in scope['compiler_inputs'])

    def file_fact(self, path, source, *, root=None, module=None, measured=False):
        """Return a reason/proof only when fixed scope authorizes whole-file exclusion."""
        _path(path)
        root=self.main_root if root is None else root
        if measured:
            return None
        generic = file_fact(path)
        if generic is not None:
            return generic
        source_sha = hashlib.sha256(source.encode() if isinstance(source, str) else source).hexdigest()
        records = self.files.get((root, path), ())
        if (root, path) in self.app_inputs or any(_contains(p, path) for p in self.app_roots.get(root, ())):
            return None
        if any(sha != source_sha for sha, _, _ in records):
            raise ValueError('Android scope target source SHA differs')
        if not self.complete:
            return None
        roles = {role for _, role, owner in records if module is None or owner == module}
        if 'app_source' in roles:
            return None
        # Multiple non-App component roles need to agree before selecting a reason.
        reasons = {REASONS[role] for role in roles if role in REASONS}
        if len(reasons) == 1:
            return dict(reason=reasons.pop(), proof_kind='component_model')
        if root!=self.main_root:
            return None
        for configured, match, role in self.rules:
            if path == configured or (match == 'directory' and path.startswith(configured + '/')):
                return dict(reason=role, proof_kind='project_declaration')
        return None

    def excluded_lines(self, path, source, *, root=None, module=None, measured=(), compiled=None):
        """Use existing JVM lexical/compiled proof, with all instruction rows vetoed."""
        fact = self.file_fact(path, source, root=root, module=module, measured=bool(measured))
        if fact is not None:
            return {n: fact['reason'] for n in range(1, len(source.splitlines()) + 1)}
        excluded = non_executable_lines(path, source)
        excluded.update(compiled or {})
        return {n: reason for n, reason in excluded.items() if n not in measured}
