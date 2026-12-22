"""Lifecycle and configuration seams; emulated OS results are not host acceptance."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ioscoverage.server import bootstrap
from ioscoverage.server.deployment import ServerDeploymentConfiguration
from ioscoverage.memory.config import MemoryMonitoringConfiguration as Configuration
from ioscoverage.runtime import RuntimePaths
from ioscoverage.analysis.process_orchestrator import ProcessCycleAnalysisOrchestrator
from ioscoverage.memory.events import execution
from ioscoverage.lifecycle.runtime_lock import RuntimeProcessLock, RUNTIME_LOCK_LEASE_FD_ENV


class IntegrationTests(unittest.TestCase):
    def test_readonly_check_config_with_memory_creates_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d).resolve();paths=RuntimePaths.from_root(root/'missing')
            for schema in (1,2):
                config=root/'server.json';value=dict(schema_version=schema,runtime_root=str(paths.root),memory_monitoring={'enabled':True})
                if schema==2:value['enabled_platforms']=['android']
                config.write_text(json.dumps(value))
                registry=SimpleNamespace(projects=[SimpleNamespace(platform='android')])
                with patch.object(bootstrap.ProjectRegistry,'load',return_value=registry), \
                     patch.object(bootstrap,'prepare_platform_dependencies'), \
                     patch.object(bootstrap.MemoryMonitor,'start',side_effect=AssertionError('collector created')), \
                     patch('sys.argv',['server.py','--config',str(config),'--check-config']),contextlib.redirect_stdout(io.StringIO()):
                    bootstrap.main()
                self.assertFalse(paths.root.exists())

    def test_collectors_get_only_own_fds_and_fixed_source_cwd(self):
        from ioscoverage.memory.controller import MemoryMonitor
        import socket
        from ioscoverage.source_paths import REPOSITORY_ROOT
        with tempfile.TemporaryDirectory() as d:
            paths=RuntimePaths.from_root(Path(d))
            monitor=MemoryMonitor(paths,'a'*32,Configuration(enabled=True))
            monitor.event_rx,monitor.event_tx=socket.socketpair(socket.AF_UNIX,socket.SOCK_DGRAM)
            try:
                with patch('subprocess.Popen') as popen,patch.dict(os.environ,{RUNTIME_LOCK_LEASE_FD_ENV:'9876',
                    'IOS_COVERAGE_ANDROID_ATTEMPT':'old','DEVELOPER_DIR':'old','COVERAGE_MEMORY_STAGE_FD':'9875','PYTHONPATH':'/wrong'}):
                    monitor._spawn()
                    args=popen.call_args.kwargs
                self.assertEqual(args['cwd'],REPOSITORY_ROOT)
                self.assertTrue(args['close_fds']);self.assertTrue(args['start_new_session'])
                self.assertEqual(len(args['pass_fds']),2)
                for key in (RUNTIME_LOCK_LEASE_FD_ENV,'IOS_COVERAGE_ANDROID_ATTEMPT','DEVELOPER_DIR','COVERAGE_MEMORY_STAGE_FD','PYTHONPATH'):
                    self.assertNotIn(key,args['env'])
                self.assertNotIn(9876,args['pass_fds'])
                self.assertFalse(paths.logs_dir.exists())
            finally:monitor._close_channels()

    def test_parent_observer_faults_do_not_change_business_result(self):
        payload=dict(status='complete',result=dict(orchestration_input_sha256='a'*64,output_directory='/private/tmp/fixture',summary={},idempotent_replay=True))
        observer=Mock();observer.worker_channel.side_effect=OSError('channel lost');observer.finish.side_effect=OSError('disk full')
        with tempfile.TemporaryDirectory() as d:
            owner=ProcessCycleAnalysisOrchestrator(Path(d),{},None,
                command_factory=lambda _: [sys.executable,'-c','import json; print(json.dumps('+repr(payload)+'))'],
                memory_monitor=observer,enabled_platforms=['android'])
            with execution(13,{'round_number':2}):
                result=owner.analyze('fixture',round_number=2)
            self.assertTrue(result.idempotent_replay)
            self.assertFalse(owner.has_active_process_group())
            metadata=observer.begin.call_args.args[2]
            self.assertEqual(metadata['generation'],13)
            self.assertEqual(metadata['round'],2)

    def test_existing_cli_loaders_accept_monitoring_without_starting(self):
        from ioscoverage.cli.analysis_configuration import load_analysis_configuration
        with tempfile.TemporaryDirectory() as d:
            root=Path(d).resolve();config=root/'server.json'
            config.write_text(json.dumps(dict(schema_version=2,runtime_root=str(root/'runtime'),
                                             enabled_platforms=['android'],memory_monitoring={'enabled':True})))
            with patch('ioscoverage.analysis.single_build.analyzer.ProjectRegistry.load',return_value=SimpleNamespace(projects=[])), \
                 patch.object(bootstrap.MemoryMonitor,'start',side_effect=AssertionError('must not start')):
                result=load_analysis_configuration(root/'runtime',config)
                self.assertIsNone(result.developer_dir)
            self.assertFalse((root/'runtime').exists())

    def test_shutdown_during_spawn_stops_new_collector_and_closes_its_channels(self):
        from ioscoverage.memory.controller import MemoryMonitor
        import socket
        import threading
        with tempfile.TemporaryDirectory() as d:
            monitor=MemoryMonitor(RuntimePaths.from_root(Path(d)),'a'*32,Configuration(enabled=True))
            monitor.event_rx,monitor.event_tx=socket.socketpair(socket.AF_UNIX,socket.SOCK_DGRAM)
            entered=threading.Event();release=threading.Event();process=Mock()
            def launching(*args,**kwargs):
                entered.set()
                self.assertTrue(release.wait(2))
                return process
            result=[]
            with patch('subprocess.Popen',side_effect=launching):
                worker=threading.Thread(target=lambda:result.append(monitor._spawn()))
                worker.start();self.assertTrue(entered.wait(2))
                monitor.shutdown()
                release.set();worker.join(timeout=2)
            self.assertEqual(result,[False])
            self.assertIsNone(monitor.process)
            self.assertIsNone(monitor.control)
            self.assertIsNone(monitor.event_rx)
            process.wait.assert_called_once()
            process.kill.assert_not_called()

    def test_cancellation_records_actual_result_once_after_owner_confirms_exit(self):
        import threading
        observer=Mock();observer.worker_channel.return_value=(None,{})
        ready=threading.Event();observer.begin.side_effect=lambda *args:ready.set()
        errors=[]
        with tempfile.TemporaryDirectory() as d:
            owner=ProcessCycleAnalysisOrchestrator(Path(d),{},None,enabled_platforms=['android'],
                command_factory=lambda _:[sys.executable,'-c','import time; time.sleep(10)'],memory_monitor=observer)
            def analyze():
                try:owner.analyze('fixture')
                except Exception as error:errors.append(error)
            worker=threading.Thread(target=analyze);worker.start()
            self.assertTrue(ready.wait(3));owner.cancel_active();worker.join(timeout=5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(errors[0].code,'analysis_cancelled')
            self.assertEqual(observer.finish.call_count,1)
            self.assertEqual(observer.finish.call_args.args[1],'analysis_cancelled')
