"""Operator commands select one deployment without touching another instance."""

import hashlib
import io
import json
import sqlite3
import subprocess
import tempfile
import unittest
import uuid
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from ioscoverage.cli import cleanup_runtime_data, compress_ios_macho, manage_mr_round, manage_users
from ioscoverage.lifecycle.runtime_lock import RuntimeProcessLock
from ioscoverage.runtime import RuntimePaths
from ioscoverage.server.deployment import ServerDeploymentConfiguration
from ioscoverage.storage.coverage_store import CoverageStore
from tests.helpers import project_registry


class OperatorDeploymentTests(unittest.TestCase):
    """Use real SQLite, locks and configuration files in two temporary runtimes."""

    def setUp(self):
        """Make the default point at B while explicit commands must operate on A."""
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        repository = self.root / 'source'
        subprocess.run(['git', 'init', '-q', str(repository)], check=True)
        registry = project_registry(repository)
        self.paths = {}
        self.configs = {}
        self.stores = {}
        self.cycles = {}
        for label in ('A', 'B'):
            paths = RuntimePaths.from_root(self.root / label)
            paths.prepare_directories()
            store = CoverageStore(paths.database, paths.data_dir, registry, object(), enabled_platforms=['ios'])
            cycle = store.create_cycle(dict(schema_version=1, project='ExampleApp',
                target_branch='main', base_sha='1' * 40, head_sha='2' * 40))['id']
            config = self.root / (label + '.json')
            config.write_text(json.dumps(dict(schema_version=2, runtime_root=str(paths.root), enabled_platforms=['ios'])))
            self.paths[label], self.configs[label], self.stores[label], self.cycles[label] = paths, config, store, cycle
        original_load = ServerDeploymentConfiguration.load
        self.default_selection = patch.object(ServerDeploymentConfiguration, 'load',
            side_effect=lambda path=None: original_load(self.configs['B'] if path is None else path))
        self.default_selection.start()
        self.addCleanup(self.default_selection.stop)

    def inventory(self, label):
        """Bind all bytes so mutations in the unselected runtime cannot go unnoticed."""
        root = self.paths[label].root
        return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in root.rglob('*') if p.is_file()}

    def invoke(self, entry, arguments):
        """Capture one operational command's JSON without printing runtime identifiers."""
        output = io.StringIO()
        with redirect_stdout(output):
            result = entry(arguments)
        return result, json.loads(output.getvalue())

    def test_admin_explicit_config_overrides_default_before_or_after_subcommand(self):
        """Both option placements create users only in A, never in default B."""
        untouched = self.inventory('B')
        for arguments in (
                ['--config', str(self.configs['A']), 'create-admin', '--username', 'Before.Admin'],
                ['create-admin', '--username', 'After.Admin', '--config', str(self.configs['A'])]):
            output, errors = io.StringIO(), io.StringIO()
            status = manage_users.run(arguments, config_path=self.configs['B'],
                password_reader=lambda _: 'test-owner-password', stdout=output, stderr=errors)
            self.assertEqual(status, 0, errors.getvalue())
        with sqlite3.connect(self.paths['A'].database) as database:
            self.assertEqual(database.execute('SELECT COUNT(*) FROM platform_users').fetchone()[0], 2)
        self.assertEqual(self.inventory('B'), untouched)

    def test_admin_legacy_selection_is_preserved_and_invalid_explicit_config_never_falls_back(self):
        """An absent explicit file fails before prompting or creating an account in B."""
        untouched = self.inventory('B')
        status = manage_users.run(['--config', str(self.root / 'missing.json'), 'create-admin', '--username', 'Admin'],
            config_path=self.configs['B'], password_reader=lambda _: self.fail('unexpected password prompt'),
            stdout=io.StringIO(), stderr=io.StringIO())
        self.assertEqual(status, 1)
        self.assertEqual(self.inventory('B'), untouched)
        untouched = self.inventory('A')
        status = manage_users.run(['create-admin', '--username', 'Legacy.Admin'], config_path=self.configs['B'],
            password_reader=lambda _: 'test-owner-password', stdout=io.StringIO(), stderr=io.StringIO())
        self.assertEqual(status, 0)
        self.assertEqual(self.inventory('A'), untouched)

    def test_cleanup_apply_uses_selected_runtime_and_its_lock(self):
        """Owning B cannot block A; owning A must block A without fallback to B."""
        with RuntimeProcessLock(self.paths['B'].server_lock):
            untouched = self.inventory('B')
            status, result = self.invoke(cleanup_runtime_data.main, ['--config', str(self.configs['A']), '--apply'])
            self.assertEqual(status, 0, result)
            self.assertFalse(result['dry_run'])
            self.assertEqual(self.inventory('B'), untouched)
        with RuntimeProcessLock(self.paths['A'].server_lock):
            status, result = self.invoke(cleanup_runtime_data.main, ['--config', str(self.configs['A']), '--apply'])
            self.assertEqual(status, 3)
            self.assertEqual(result['error'], 'service_running')

    def test_round_repair_changes_only_selected_database_and_honors_its_lock(self):
        """A retry requests a generation in A while the default B stays byte-identical."""
        store, cycle = self.stores['A'], self.cycles['A']
        with sqlite3.connect(self.paths['A'].database) as database:
            database.execute("UPDATE cycle_rounds SET lifecycle='finalizing' WHERE cycle_id=?", (cycle,))
        with RuntimeProcessLock(self.paths['B'].server_lock):
            untouched = self.inventory('B')
            status, state = self.invoke(manage_mr_round.main,
                ['--config', str(self.configs['A']), cycle, '1', 'retry'])
            self.assertEqual(status, 0, state)
            self.assertEqual(state['cycle_id'], cycle)
            self.assertEqual(store.analysis_state_store.get_state(cycle)['requested_generation'], 1)
            self.assertEqual(self.inventory('B'), untouched)
        with RuntimeProcessLock(self.paths['A'].server_lock):
            status, result = self.invoke(manage_mr_round.main,
                [cycle, '1', 'status', '--config', str(self.configs['A'])])
            self.assertEqual(status, 3)
            self.assertEqual(result['error'], 'round_administration_failed')

    def test_macho_command_uses_selected_lock_before_resolving_build(self):
        """The real maintenance path chooses A and cannot silently inspect default B."""
        arguments = ['--config', str(self.configs['A']), '--cycle-id', self.cycles['A'], '--build-id', str(uuid.uuid4())]
        with RuntimeProcessLock(self.paths['A'].server_lock):
            untouched = self.inventory('B')
            status, result = self.invoke(compress_ios_macho.main, arguments)
            self.assertEqual(status, 3)
            self.assertIn('already owned', result['message'])
            self.assertEqual(self.inventory('B'), untouched)
        with RuntimeProcessLock(self.paths['B'].server_lock):
            status, result = self.invoke(compress_ios_macho.main, arguments)
            self.assertEqual(status, 3)
            self.assertEqual(result['error'], 'compression_build_invalid')

    def test_operational_commands_reject_invalid_explicit_config_without_fallback(self):
        """Missing explicit configuration never redirects maintenance to default B."""
        entries = (
            (cleanup_runtime_data.main, []),
            (compress_ios_macho.main, ['--cycle-id', self.cycles['A'], '--build-id', str(uuid.uuid4())]),
            (manage_mr_round.main, [self.cycles['A'], '1', 'status']),
        )
        untouched = self.inventory('B')
        for entry, arguments in entries:
            status, _ = self.invoke(entry, ['--config', str(self.root / 'missing.json')] + arguments)
            self.assertEqual(status, 3)
            self.assertEqual(self.inventory('B'), untouched)

    def test_maintenance_without_config_preserves_default_instance_selection(self):
        """Legacy commands still select B; their locks never redirect writes to A."""
        untouched = self.inventory('A')
        status, state = self.invoke(manage_mr_round.main, [self.cycles['B'], '1', 'status'])
        self.assertEqual(status, 0, state)
        self.assertEqual(state['cycle_id'], self.cycles['B'])
        with RuntimeProcessLock(self.paths['B'].server_lock):
            status, result = self.invoke(cleanup_runtime_data.main, ['--apply'])
            self.assertEqual(status, 3)
            self.assertEqual(result['error'], 'service_running')
            status, result = self.invoke(compress_ios_macho.main,
                ['--cycle-id', self.cycles['B'], '--build-id', str(uuid.uuid4())])
            self.assertEqual(status, 3)
            self.assertIn('already owned', result['message'])
        self.assertEqual(self.inventory('A'), untouched)


if __name__ == '__main__':
    unittest.main()
