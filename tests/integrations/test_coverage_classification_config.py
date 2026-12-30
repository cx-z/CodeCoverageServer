"""Trusted role rules are bounded, immutable and identical in child workers."""

import copy
import unittest

from ioscoverage.coverage_classification import (
    ClassificationConfigError, freeze_project_classification,
    normalize_project_classification, project_classification_document,
)
from ioscoverage.projects import ProjectRegistry, ProjectRegistryError
from tests.integrations import test_project_registry as registry_fixture


class ClassificationRulesTests(unittest.TestCase):
    def rule(self, path="tools", match="directory", role="host_tool"):
        return dict(path=path, match=match, role=role)

    def document(self, *rules):
        return dict(schema_version=1, non_app_paths=list(rules))

    def test_empty_configuration_is_current_normalized_contract(self):
        self.assertEqual(normalize_project_classification(None), self.document())
        self.assertEqual(freeze_project_classification(None), ())

    def test_snapshot_does_not_share_mutable_rules_with_requests(self):
        document = self.document(self.rule(), self.rule("viewer", role="documentation_tool"))
        frozen = freeze_project_classification(document)
        document["non_app_paths"][0]["path"] = "app"
        transported = project_classification_document(frozen)
        transported["non_app_paths"].clear()
        self.assertEqual(project_classification_document(frozen)["non_app_paths"][0]["path"], "tools")

    def test_rejects_unsafe_unknown_and_unbounded_rules(self):
        rules = [self.rule(path) for path in (
            "", ".", "/tools", "../tools", "a/../tools", "a//b", "a/./b", "tools/", "a\\b", "a\nb", "a\x00b", "x"*513)]
        rules += [self.rule(match="regex"), self.rule(role="exclude_all"), self.rule(role=[])]
        for rule in rules:
            with self.subTest(rule=rule), self.assertRaises(ClassificationConfigError):
                freeze_project_classification(self.document(rule))
        for document in (self.document(*[self.rule("p"+str(i)) for i in range(257)]),
                         dict(schema_version=True, non_app_paths=[]),
                         dict(schema_version=1, non_app_paths=[], command="echo x"),
                         self.document(self.rule(), self.rule()),
                         self.document(self.rule(), self.rule("tools/Main.java", "file")),
                         self.document(self.rule("tools", "file"), self.rule("tools", "directory"))):
            with self.subTest(document=document), self.assertRaises(ClassificationConfigError):
                freeze_project_classification(document)

    def test_canonical_rule_order_keeps_transport_identity_stable(self):
        first = self.document(self.rule("z"), self.rule("a"))
        second = self.document(*reversed(first["non_app_paths"]))
        self.assertEqual(freeze_project_classification(first), freeze_project_classification(second))


class ClassificationRegistryTests(unittest.TestCase):
    setUp = registry_fixture.RuntimeAndProjectRegistryTests.setUp
    tearDown = registry_fixture.RuntimeAndProjectRegistryTests.tearDown
    payload = registry_fixture.RuntimeAndProjectRegistryTests.payload
    def test_role_snapshot_survives_actual_registry_worker_transport(self):
        payload = self.payload()
        rules = dict(schema_version=1, non_app_paths=[dict(path="tools", match="directory", role="host_tool")])
        payload["projects"][0]["coverage_classification"] = copy.deepcopy(rules)
        registry = ProjectRegistry.from_document(payload)
        payload["projects"][0]["coverage_classification"]["non_app_paths"][0]["path"] = "app"
        restored = ProjectRegistry.from_document(registry.to_document())
        self.assertEqual(restored.require("app-a").coverage_classification, (("tools", "directory", "host_tool"),))
        self.assertEqual(restored.require("app-b").coverage_classification, ())

    def test_invalid_roles_fail_at_configuration_load(self):
        payload = self.payload()
        payload["projects"][0]["coverage_classification"] = dict(schema_version=1,
            non_app_paths=[dict(path="app", match="directory", role="exclude_all")])
        with self.assertRaises(ProjectRegistryError):
            ProjectRegistry.from_document(payload)
