"""Read-only deployment failures and explicit platform dependency boundaries."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from ioscoverage.runtime import RuntimePaths
from ioscoverage.cli.analysis_configuration import load_analysis_configuration
from ioscoverage.server import bootstrap
from ioscoverage.server.deployment import ServerDeploymentConfiguration, ServerDeploymentConfigurationError
from ioscoverage.server.platform_dependencies import prepare_platform_dependencies
from ioscoverage.storage.coverage_store import CoverageStore
from ioscoverage.analysis.process_orchestrator import ProcessCycleAnalysisOrchestrator
from ioscoverage.analysis.single_build.analyzer import AnalysisConfiguration, SingleBuildAnalyzer, SingleBuildAnalysisError
from ioscoverage.analysis.orchestrator import CycleAnalysisOrchestrator, CycleAnalysisOrchestrationError
from ioscoverage.lifecycle.runtime_lock import RuntimeProcessLock
from tests.helpers import project_registry
from ioscoverage.source_paths import REPOSITORY_ROOT


class PlatformDeploymentTests(unittest.TestCase):
    """OS emulation proves selection rules, never Linux host acceptance."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.paths = RuntimePaths.from_root(self.root / 'runtime')
        self.config = self.root / 'server.json'

    def load(self, platforms, **extra):
        payload = dict(schema_version=2, runtime_root=str(self.paths.root), enabled_platforms=platforms)
        payload.update(extra)
        self.config.write_text(json.dumps(payload))
        return ServerDeploymentConfiguration.load(self.config)

    def test_schema2_rejects_invalid_choices_without_creating_runtime(self):
        for values in ([], ['go'], ['ios', 'ios'], ['unknown'], 'android', [True], {}, None):
            with self.subTest(values=values), self.assertRaises(ServerDeploymentConfigurationError):
                self.load(values)
        for extra in (dict(schema_version=True), dict(schema_version=2.0), dict(ios_macho_compression=True)):
            with self.subTest(extra=extra), self.assertRaises(ServerDeploymentConfigurationError):
                self.load(['android'], **extra)
        self.assertFalse(self.paths.root.exists())

    def test_os_selection_matrix_and_schema1_linux_rejection(self):
        with patch('ioscoverage.platforms.platform.system', return_value='Darwin'):
            for values in (['ios'], ['android'], ['ios', 'android']):
                self.assertEqual(self.load(values).enabled_platforms, frozenset(values))
        with patch('ioscoverage.platforms.platform.system', return_value='Linux'):
            self.assertEqual(self.load(['android']).enabled_platforms, frozenset(['android']))
            for values in (['ios'], ['ios', 'android'], ['go'], ['android', 'go']):
                with self.subTest(values=values), self.assertRaises(ServerDeploymentConfigurationError):
                    self.load(values)
            self.config.write_text(json.dumps(dict(schema_version=1, runtime_root=str(self.paths.root))))
            with self.assertRaises(ServerDeploymentConfigurationError):
                ServerDeploymentConfiguration.load(self.config)
        with patch('ioscoverage.platforms.platform.system', return_value='Windows'):
            with self.assertRaises(ServerDeploymentConfigurationError):
                self.load(['android'])

    def test_schema1_does_not_silently_accept_schema2_selection(self):
        with self.assertRaises(ServerDeploymentConfigurationError):
            self.load(['android'], schema_version=1)

    def test_linux_shell_entries_refuse_before_darwin_inspection(self):
        """Emulated uname checks guidance only; no service is inspected or signalled."""
        commands = self.root / 'bin'
        commands.mkdir()
        uname = commands / 'uname'
        uname.write_text('#!/bin/sh\nprintf "Linux\\n"\n')
        uname.chmod(0o700)
        for entry in ('start_coverage_server.sh', 'scripts/start_coverage_server.sh', 'stop_coverage_server.sh'):
            result = subprocess.run(['/bin/bash', str(REPOSITORY_ROOT / entry)],
                env=dict(os.environ, PATH=str(commands) + os.pathsep + os.defpath), capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn('systemd', result.stderr)

    def test_missing_and_corrupt_android_dependencies_fail_read_only(self):
        """Real file failures reject before Java invocation or runtime state creation."""
        self.paths.config_dir.mkdir(parents=True)
        for config, message in (
                (dict(java='/nonexistent/jdk/bin/java', helper_home='/nonexistent/helper'), 'dependency is missing'),
                (dict(java=None, helper_home=[]), 'dependency integrity or execution validation failed')):
            (self.paths.config_dir / 'android_analysis.json').write_text(json.dumps(config))
            with self.assertRaisesRegex(ValueError, message):
                prepare_platform_dependencies(self.paths, ['android'], strict=True)
            self.assertFalse(self.paths.state_dir.exists())
            self.assertFalse(self.paths.database.exists())

    def test_registry_reduction_refuses_before_database_creation(self):
        deployment = self.load(['android'])
        registry = SimpleNamespace(projects=[SimpleNamespace(platform='ios')])
        with self.assertRaisesRegex(ValueError, 'not enabled'):
            deployment.validate_registry(registry)
        with self.assertRaisesRegex(ValueError, 'not enabled'):
            CoverageStore(self.paths.database, self.paths.data_dir, registry, enabled_platforms=['android'])
        self.assertFalse(self.paths.root.exists())

    def test_dependency_checks_only_selected_platforms_and_schema1_compatibility(self):
        with patch('ioscoverage.server.platform_dependencies.XcodeArtifactValidator') as xcode, \
             patch('ioscoverage.analysis.android.toolchain.load', side_effect=ValueError('not installed')) as android:
            prepare_platform_dependencies(self.paths, ['ios'], strict=True)
            android.assert_not_called()
            xcode.assert_called_once()
            xcode.reset_mock()
            with self.assertRaisesRegex(ValueError, 'Android analysis dependency'):
                prepare_platform_dependencies(self.paths, ['android'], strict=True)
            xcode.assert_not_called()
            android.reset_mock()
            prepare_platform_dependencies(self.paths, ['ios', 'android'], strict=False)
            android.assert_not_called()
        self.assertFalse(self.paths.root.exists())

    def test_main_dependency_failure_does_not_create_tokens_database_or_logs(self):
        deployment = self.load(['android'])
        registry = SimpleNamespace(projects=[SimpleNamespace(platform='android')])
        with patch.object(bootstrap.ServerDeploymentConfiguration, 'load', return_value=deployment), \
             patch.object(bootstrap.ProjectRegistry, 'load', return_value=registry), \
             patch('ioscoverage.analysis.android.toolchain.load', side_effect=ValueError('missing')), \
             patch('sys.argv', ['server.py']):
            with self.assertRaisesRegex(SystemExit, 'Android analysis dependency'):
                bootstrap.main()
        self.assertFalse(self.paths.root.exists())

    def test_diagnostics_use_deployment_selection_and_cannot_change_runtime(self):
        deployment = self.load(['android'])
        registry = SimpleNamespace(projects=[SimpleNamespace(platform='android')])
        with patch('ioscoverage.analysis.single_build.analyzer.ProjectRegistry.load', return_value=registry):
            config = load_analysis_configuration(self.paths.root, self.config)
            self.assertEqual(config.enabled_platforms, deployment.enabled_platforms)
            self.assertIsNone(config.developer_dir)
            with self.assertRaisesRegex(SingleBuildAnalysisError, 'runtime must match'):
                load_analysis_configuration(self.root / 'other', self.config)
            with self.assertRaisesRegex(SingleBuildAnalysisError, 'not enabled'):
                SingleBuildAnalyzer(config).analyze('ignored', 'ignored', [])
        self.assertFalse(self.paths.root.exists())

    def test_parent_snapshot_is_fixed_and_android_has_no_developer_argument(self):
        selected = ['android']
        parent = ProcessCycleAnalysisOrchestrator(self.paths.root, {}, None, enabled_platforms=selected)
        selected.append('ios')
        command = parent._worker_command('cycle')
        self.assertNotIn('--developer-dir', command)
        self.assertEqual(command[command.index('--enabled-platforms') + 1], 'android')

    def test_real_worker_rejects_registry_outside_parent_selection(self):
        """The controlled child checks the pinned snapshot before any engine or DB access."""
        repository = self.root / 'source'
        subprocess.run(['git', 'init', '-q', str(repository)], check=True)
        registry = project_registry(repository)
        with RuntimeProcessLock(self.paths.server_lock) as lease:
            parent = ProcessCycleAnalysisOrchestrator(self.paths.root, registry.to_document(), None,
                enabled_platforms=['android'], runtime_lock_descriptor=lease.lease_descriptor)
            with self.assertRaises(CycleAnalysisOrchestrationError) as failure:
                parent.analyze('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa')
            self.assertEqual(failure.exception.stage, 'snapshot')
            self.assertEqual(failure.exception.code, 'analysis_configuration_invalid')
            self.assertFalse(parent.has_active_process_group())
        self.assertFalse(self.paths.database.exists())

    def test_dispatch_refuses_disabled_trusted_project_before_engine_execution(self):
        definition = SimpleNamespace(platform='ios', coverage_engine='llvm')
        registry = SimpleNamespace(require=lambda _: definition)
        config = AnalysisConfiguration(self.paths.database, self.paths.data_dir,
            self.paths.analysis_dir / 'single-build', project_registry=registry, enabled_platforms=['android'])
        analyzer = CycleAnalysisOrchestrator(config)
        with patch.object(analyzer, '_load_snapshot', return_value={'cycle': {'project': 'example'}}), \
             patch.object(analyzer, '_publish_failure'), \
             patch.object(analyzer.single_build_analyzer, 'analyze') as llvm:
            with self.assertRaises(CycleAnalysisOrchestrationError) as failure:
                analyzer.analyze('aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa')
            self.assertEqual(failure.exception.code, 'platform_not_enabled')
            llvm.assert_not_called()


if __name__ == '__main__':
    unittest.main()
