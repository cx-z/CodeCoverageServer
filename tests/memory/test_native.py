"""Real Darwin tests. These operate only disposable processes/runtimes."""

import json
import os
import platform
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from ioscoverage.memory.config import MemoryMonitoringConfiguration as Configuration
from ioscoverage.memory.controller import MemoryMonitor
from ioscoverage.memory.reader import MonitorReader
from ioscoverage.runtime import RuntimePaths
from ioscoverage.cli.memory_monitor import diagnostic
from ioscoverage.memory.events import TOKEN_ENV
from ioscoverage.memory.clock import monotonic


@unittest.skipUnless(platform.system() == 'Darwin', 'Darwin native monitoring only')
class NativeTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='memory-native-')
        self.addCleanup(self.temp.cleanup)
        self.paths=RuntimePaths.from_root(Path(self.temp.name))
        self.monitors=[];self.children=[]
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for p in self.children:
            if p.poll() is None:
                try:os.killpg(p.pid,signal.SIGTERM)
                except ProcessLookupError:pass
            p.wait(timeout=5)
        for m in self.monitors:m.shutdown()

    def wait(self, predicate, timeout=8):
        deadline=monotonic()+timeout
        while monotonic()<deadline:
            try:
                value=predicate()
                if value:return value
            except (OSError,ValueError):pass
            time.sleep(.04)
        self.fail('isolated telemetry deadline expired')

    def monitor(self, suffix='a'):
        paths=RuntimePaths.from_root(self.paths.root/suffix)
        m=MemoryMonitor(paths,suffix*32,Configuration(enabled=True))
        self.monitors.append(m);m.start()
        self.wait(lambda:m.updated is not None)
        return m

    def allocate(self, seconds=5, megabytes=24):
        p=subprocess.Popen([sys.executable,'-c',
            'import time; memory=bytearray('+str(megabytes)+'*1024*1024); time.sleep('+str(seconds)+')'],
            start_new_session=True,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        self.children.append(p);return p

    def test_four_groups_external_same_name_and_isolated_runtime_diagnostics(self):
        m=self.monitor();other=self.monitor('c')
        children=[self.allocate(5,16+i*4) for i in range(4)]
        external=self.allocate(5,80)
        for i,p in enumerate(children):m.begin(str(i)*32,p.pid,dict(project='fiction',platform='android',generation=i+1,round=1),'token')
        r=MonitorReader(m.root)
        self.wait(lambda:len(r.list_records())==4)
        response=diagnostic(m.root,'0'*32,1,m.instance)
        self.assertEqual(response['diagnostic']['interval_ms'],250)
        with self.assertRaises(ValueError):diagnostic(other.root,'0'*32,1,other.instance)
        self.wait(lambda:r.record('0'*32).get('diagnostic_history'))
        for p in children:p.wait(timeout=6)
        for i in range(4):m.finish(str(i)*32,'success')
        self.wait(lambda:all(v.get('ended') for v in r.list_records()))
        for task in r.list_records():
            self.assertGreater(task['summary']['rss']['peak_bytes'],16<<20)
            members=task['summary']['rss']['peak_members']
            self.assertNotIn(external.pid,[x['pid'] for x in members])
            self.assertEqual({x['pgid'] for x in members},{task['pgid']})
            self.assertEqual(task['generation'],int(task['id'][0])+1)
            self.assertIsNotNone(task['near_peak'])
        points=list(r.points(m.instance,'0'*32))
        self.assertTrue(any(p.get('interval')==.25 for p in points))
        self.assertTrue(any(p.get('interval')==1 for p in points))
        self.assertEqual(MonitorReader(other.root).list_records(),[])

    def test_collector_crash_restarts_once_and_preserves_observed_summary(self):
        m=self.monitor();p=self.allocate(9,32)
        identity='d'*32;m.begin(identity,p.pid,dict(project='fiction',platform='ios',generation=7,round=2),'token')
        r=MonitorReader(m.root)
        self.wait(lambda:r.record(identity) and r.record(identity).get('summary',{}).get('valid_points',0)>0)
        old=m.process;old.kill();old.wait(timeout=3)
        self.wait(lambda:m.process is not old and m.process.poll() is None)
        self.wait(lambda:r.record(identity).get('restart_gap'))
        self.assertEqual(m.restarts,1)
        second=m.process;second.kill();second.wait(timeout=3)
        self.wait(lambda:m.error=='collector_disabled_after_repeated_failure')
        self.assertIsNone(p.poll())
        m.finish(identity,'business_still_running')
        self.assertIn('degraded',m.status()['collection'])

    def test_worker_stage_fd_has_no_control_authority_and_nonrepo_import(self):
        m=self.monitor();attempt='e'*32
        fd,environment=m.worker_channel(attempt)
        env=dict(os.environ,**environment);env.pop('PYTHONPATH',None)
        program='''
import json,os,time
from ioscoverage.memory.events import configure_worker,span,observer
configure_worker()
with span('controlled_worker'):
 observer().send('register',id='forged',record={'pgid':1},token='forged')
 time.sleep(1)
'''
        from ioscoverage.source_paths import REPOSITORY_ROOT
        p=subprocess.Popen([sys.executable,'-c',program],cwd=REPOSITORY_ROOT,env=env,
                           close_fds=True,pass_fds=(fd,),start_new_session=True)
        os.close(fd);self.children.append(p)
        m.begin(attempt,p.pid,dict(project='fiction',platform='android',generation=1,round=1),environment[TOKEN_ENV])
        p.wait(timeout=5);m.finish(attempt,'success')
        r=MonitorReader(m.root)
        self.wait(lambda:r.record(attempt) and r.record(attempt).get('ended'))
        self.assertIsNone(r.record('forged'))
        self.assertTrue(any(s['label']=='controlled_worker' for s in r.stages(attempt)))
        self.assertEqual(os.get_inheritable(m.event_tx.fileno()),False)

    def test_group_member_failure_pid_reuse_and_escape_are_invalid(self):
        from ioscoverage.memory.sampling import GroupSampler
        native=Mock()
        native.pids.return_value={1,2}
        native.process.side_effect=lambda pid,birth=None:dict(pid=pid,pgid=1,start=[pid,0],complete=True,rss=10,footprint=20)
        sampler=GroupSampler(native,1,[1,0]);self.assertTrue(sampler.sample(1)['complete'])
        native.process.side_effect=lambda pid,birth=None:dict(pid=pid,pgid=1,start=[9,0],complete=(pid==1),rss=10,footprint=20)
        result=sampler.sample(1);self.assertFalse(result['complete']);self.assertIsNone(result['rss'])
        native.pids.return_value={2}
        native.process.side_effect=lambda pid,birth=None:dict(pid=pid,pgid=8 if pid==1 else 1,start=[pid,0],complete=True,rss=10,footprint=20)
        self.assertIn('escaped_descendant',sampler.sample(1)['reasons'])

    def test_shutdown_timeout_is_only_monitor_health(self):
        m=MemoryMonitor(self.paths,'f'*32,Configuration(enabled=True))
        m.process=Mock();m.process.wait.side_effect=subprocess.TimeoutExpired('collector',5)
        m.shutdown()
        self.assertEqual(m.error,'collector_shutdown_timeout')
        m.process.kill.assert_not_called();m.process.terminate.assert_not_called()

    def test_native_bsd_layout_and_reference_rss(self):
        from ioscoverage.memory.native import DarwinMetrics
        native=DarwinMetrics()
        import resource
        sum(range(2000000))
        reference_cpu=resource.getrusage(resource.RUSAGE_SELF)
        actual=native.process(os.getpid())['cpu_seconds']
        self.assertLess(abs(actual-reference_cpu.ru_utime-reference_cpu.ru_stime),.02)
        p=self.allocate(3,40)
        self.wait(lambda:native.process(p.pid).get('rss',0)>40<<20)
        reference=subprocess.check_output(['/bin/ps','-o','rss=','-p',str(p.pid)],text=True)
        item=native.process(p.pid)
        self.assertLess(abs(item['rss']-int(reference)*1024),5<<20)
        self.assertGreater(item['footprint'],35<<20)
        self.assertGreaterEqual(item['lifetime_max_footprint'],item['footprint'])

    def test_parent_crash_keeps_business_lease_and_collector_only_observes(self):
        from ioscoverage.source_paths import REPOSITORY_ROOT
        from ioscoverage.lifecycle.runtime_lock import RuntimeProcessLock, RuntimeLockError
        root=self.paths.root/'parent-crash';root.mkdir()
        program=r'''
import json,sys,time,subprocess
from pathlib import Path
from ioscoverage.runtime import RuntimePaths
from ioscoverage.lifecycle.runtime_lock import RuntimeProcessLock
from ioscoverage.memory.controller import MemoryMonitor
from ioscoverage.memory.config import MemoryMonitoringConfiguration
paths=RuntimePaths.from_root(Path(sys.argv[1]))
lease=RuntimeProcessLock(paths.server_lock);lease.acquire()
monitor=MemoryMonitor(paths,'9'*32,MemoryMonitoringConfiguration(enabled=True));monitor.start()
child=subprocess.Popen([sys.executable,'-c','import time; data=bytearray(16000000); time.sleep(6)'],
 close_fds=True,pass_fds=(lease.lease_descriptor,),start_new_session=True)
monitor.begin('8'*32,child.pid,dict(project='fiction',platform='android',generation=1,round=1),'none')
while monitor.updated is None:time.sleep(.02)
(paths.root/'ready.json').write_text(json.dumps({'child':child.pid,'collector':monitor.process.pid}))
while True:time.sleep(.1)
'''
        parent=subprocess.Popen([sys.executable,'-c',program,str(root)],cwd=REPOSITORY_ROOT,start_new_session=True)
        self.children.append(parent)
        self.wait(lambda:(root/'ready.json').exists())
        info=json.loads((root/'ready.json').read_text())
        parent.kill();parent.wait(timeout=3)
        with self.assertRaises(RuntimeLockError):RuntimeProcessLock(root/'state/server.lock').acquire()
        r=MonitorReader(root/'logs/memory')
        self.wait(lambda:r.record('9'*32).get('orphan'))
        # Native group observation is not an ownership substitute; lease remains real.
        with self.assertRaises(RuntimeLockError):RuntimeProcessLock(root/'state/server.lock').acquire()
        self.wait(lambda:r.record('8'*32).get('ended'),timeout=10)
        with RuntimeProcessLock(root/'state/server.lock'):pass
        self.assertEqual(r.record('8'*32)['owner'],'orphan_unknown')

    def test_collector_from_nonrepository_cwd_ignores_poison_package(self):
        caller=self.paths.root/'caller';caller.mkdir()
        package=caller/'ioscoverage';package.mkdir();(package/'__init__.py').write_text('raise RuntimeError("wrong checkout")')
        previous=os.getcwd()
        try:
            os.chdir(caller)
            with patch.dict(os.environ,{'PYTHONPATH':str(caller)}):
                m=self.monitor()
            self.assertEqual(os.getcwd(),str(caller))
            record=MonitorReader(m.root).record(m.instance)
            self.assertEqual(record['version'],'memory-monitor/1')
        finally:
            os.chdir(previous)
