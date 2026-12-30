"""File-role exclusion requires fixed scope proof, never source-set spelling."""

import copy
import hashlib
import json
import unittest
from types import SimpleNamespace

from ioscoverage.analysis.android.measurability import Classifier, create, validate
from ioscoverage.coverage_classification import freeze_project_classification


def model(components, *, complete=True):
    if not any(c['role'] == 'app_source' and c['module_id'] == ':app' for c in components):
        components = [*components, component('app_source', 'app/ScopeAnchor.java', 'class Anchor {}',name='scopeAnchor')]
    return dict(format='android-source-scope/1', schema_version=1, git_sha='a'*40,
                app_module=':app', variant='demoDebug', application_id='fixture', toolchain=dict(agp='8.10.1', gradle='8.13', kotlin='1.8.10', jdk='21'),
                exporter=dict(init_sha256='1'*64, normalizer_sha256='2'*64),
                app_inputs_complete=complete, limitations=[] if complete else ['dynamic_inputs_unproven'],
                roots=[dict(source_root_id='main', kind='main', commit='a'*40)],
                components=components, compiler_inputs=[])


def component(role, path, source, *, root=None, module=':app', name=None):
    return dict(module_id=module, source_root_id='main', commit='a'*40,
                name=name or role, variant='demoDebug', role=role,
                source_sets=[dict(name='custom', roots=[root or path.rsplit('/', 1)[0]])],
                files=[dict(path=path, sha256=hashlib.sha256(source.encode()).hexdigest())])


class AndroidMeasurabilityTests(unittest.TestCase):
    source = 'class App { int value = run(); }\n'

    def context(self, scope=None, rules=()):
        return create(project='fixture', git_sha='a'*40, variant='demoDebug',
                      rules=rules, scope=scope)

    def test_component_proof_excludes_tests_and_host_java_without_name_blacklists(self):
        for role, path in (('unit_test', 'checks/flavored/Case.java'),
                           ('instrumentation_test', 'integration/Suite.kt'),
                           ('host_tool', 'scripts/compiler/Program.java')):
            with self.subTest(role=role):
                scope = model([component(role, path, self.source)])
                fact = Classifier(self.context(scope)).file_fact(path, self.source)
                self.assertEqual(fact['proof_kind'], 'component_model')
                self.assertIn(fact['reason'], ('test_component', 'host_tool'))

    def test_main_remapping_shared_input_thirdparty_debug_and_generated_stay_eligible(self):
        for path in ('app/src/test/java/Main.java', 'app/src/thirdparty/java/Main.java',
                     'app/src/debug/java/DebugTest.java', 'app/generated/GeneratedData.kt'):
            with self.subTest(path=path):
                scope = model([component('unit_test', path, self.source),
                               component('app_source', path, self.source)])
                self.assertIsNone(Classifier(self.context(scope)).file_fact(path, self.source))

    def test_absence_from_app_class_inventory_is_never_role_proof(self):
        rules = freeze_project_classification(dict(schema_version=1, non_app_paths=[
            dict(path='tools', match='directory', role='host_tool')]))
        for scope in (None, model([component('unit_test', 'checks/A.java', self.source)], complete=False)):
            with self.subTest(scope=scope):
                self.assertIsNone(Classifier(self.context(scope, rules)).file_fact('tools/Program.java', self.source))

    def test_project_role_conflicts_with_effective_app_root_before_class_existence(self):
        rules = freeze_project_classification(dict(schema_version=1, non_app_paths=[
            dict(path='app/src/test', match='directory', role='host_tool')]))
        scope = model([component('app_source', 'app/src/test/java/Real.java', self.source,
                                 root='app/src/test/java')])
        with self.assertRaisesRegex(ValueError, 'conflicts with App input'):
            self.context(scope, rules)

    def test_exact_project_roles_and_full_path_segments_require_complete_scope(self):
        rules = freeze_project_classification(dict(schema_version=1, non_app_paths=[
            dict(path='viewer', match='directory', role='documentation_tool')]))
        scope = model([component('app_source', 'app/code/App.java', self.source)])
        classifier = Classifier(self.context(scope, rules))
        self.assertEqual(classifier.file_fact('viewer/index.js', 'run()')['reason'], 'documentation_tool')
        self.assertIsNone(classifier.file_fact('viewer-app/index.js', 'run()'))
        self.assertIsNone(classifier.file_fact('app/assets/index.js', 'run()'))

    def test_source_and_target_tampering_reject_instead_of_turning_into_empty_scope(self):
        path = 'checks/A.java'
        document = self.context(model([component('unit_test', path, self.source)]))
        with self.assertRaisesRegex(ValueError, 'SHA differs'):
            Classifier(document).file_fact(path, self.source + 'run();')
        for field, value in (('git_sha', 'b'*40), ('variant', 'release'),
                             ('configuration_sha256', 'f'*64), ('scope_sha256', 'f'*64)):
            tampered = copy.deepcopy(document); tampered[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate(tampered, project='fixture', git_sha='a'*40, variant='demoDebug')

    def test_current_measured_partial_and_zero_hit_instructions_veto_all_exclusions(self):
        path = 'checks/Model.kt'
        source = '// compiler maps a runtime instruction here\n'
        classifier = Classifier(self.context(model([component('unit_test', path, source)])))
        self.assertIsNone(classifier.file_fact(path, source, measured=True))
        self.assertEqual(classifier.excluded_lines(path, source, measured={1}, compiled={1:'compiler_proven_declaration'}), {})

    def test_policy_configuration_and_model_change_derived_identity(self):
        from ioscoverage.analysis.android.measurability import digest
        baseline = self.context()
        rules = freeze_project_classification(dict(schema_version=1, non_app_paths=[
            dict(path='tools', match='directory', role='host_tool')]))
        changed = self.context(rules=rules)
        scoped = self.context(model([component('app_source', 'app/Code.java', self.source)]))
        self.assertEqual(len({digest(baseline), digest(changed), digest(scoped)}), 3)

    def test_formal_deletion_only_test_file_does_not_claim_empty_target_source(self):
        from ioscoverage.analysis.android.analyzer import AndroidCycleAnalyzer
        path='checks/A.java'
        classifier=Classifier(self.context(model([component('unit_test',path,self.source)])))
        manifest=dict(merge_base_sha='b'*40,git_sha='a'*40,build_id='fixture')
        bundle={'source-index.json':json.dumps(dict(roots=[dict(source_root_id='main',kind='main')],files=[])).encode()}
        for status in ('M','D'):
            with self.subTest(status=status):
                target='b/'+path if status=='M' else '/dev/null'
                repository=SimpleNamespace(diff_text=lambda *args:(status+'\0'+path+'\0',
                    'diff --git a/'+path+' b/'+path+'\n--- a/'+path+'\n+++ '+target+'\n@@ -2 +1,0 @@\n-// removed\n'))
                lines,counts,files=AndroidCycleAnalyzer.__new__(AndroidCycleAnalyzer)._diff(
                    repository,manifest,bundle,[],'0'*64,classifier=classifier)
                self.assertEqual(lines,[])
                self.assertEqual(counts['changed_new_side'],0)
                self.assertEqual(counts['deleted_excluded'],1)
                self.assertEqual(files[0]['repo_relative_path'],path)
