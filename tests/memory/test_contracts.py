import io
import json
import os
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from ioscoverage.memory.config import MemoryMonitoringConfiguration as Configuration
from ioscoverage.memory.summary import Summary, near_peak, add_clipped_interval
from ioscoverage.memory.store import MonitorStore
from ioscoverage.memory.reader import MonitorReader
from ioscoverage.memory.export import export
from ioscoverage.memory.events import EventSender, span, clean_environment
from ioscoverage.server.deployment import ServerDeploymentConfiguration
from ioscoverage.runtime import RuntimePaths
from ioscoverage.memory.controller import MemoryMonitor


def point(t, value, *, complete=True, interval=1, utc=None):
    return dict(type='sample', id='task', instance='instance', mono=t, utc=t if utc is None else utc,
                rss=value if complete else None, footprint=value if complete else None,
                interval=interval, complete=complete, members=[], reasons=[])


class ConfigurationTests(unittest.TestCase):
    def test_schemas_defaults_and_strict_values_are_pure(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            for schema in (1,2):
                payload = dict(schema_version=schema, runtime_root=str(root/'missing'))
                if schema == 2:
                    payload['enabled_platforms'] = ['android']
                for section in ('absent', {'enabled':False}, {'enabled':True}):
                    value = dict(payload)
                    if section != 'absent': value['memory_monitoring']=section
                    path = root/'server.json';path.write_text(json.dumps(value))
                    config = ServerDeploymentConfiguration.load(path)
                    self.assertEqual(config.memory_monitoring.enabled, section == {'enabled':True})
                    self.assertEqual(config.memory_monitoring.active_interval_ms,1000)
                    self.assertEqual(config.memory_monitoring.host_interval_ms,5000)
                    self.assertEqual(config.memory_monitoring.samples_quota_bytes,2 << 30)
                    self.assertEqual(config.memory_monitoring.catalog_quota_bytes,256 << 20)
                invalid = [None, True, {}, {'enabled':1}, {'enabled':False,'extra':1},
                           {'enabled':False,'active_interval_ms':250}, {'enabled':False,'limit_bytes':True},
                           {'enabled':False,'warning_bytes':3,'limit_bytes':2},
                           {'enabled':False,'samples_quota_bytes':1024},
                           {'enabled':False,'samples_quota_bytes':True},
                           {'enabled':False,'catalog_quota_bytes':True},
                           {'enabled':False,'catalog_quota_bytes':7 << 20},
                           {'enabled':False,'samples_quota_bytes':17 << 30},
                           {'enabled':False,'catalog_quota_bytes':2 << 30},
                           {'enabled':False,'active_interval_ms':6000,'idle_interval_ms':5000}]
                for section in invalid:
                    payload['memory_monitoring']=section;path.write_text(json.dumps(payload))
                    with self.subTest(schema=schema,section=section),self.assertRaises(ValueError):
                        ServerDeploymentConfiguration.load(path)
            self.assertFalse((root/'missing').exists())

    def test_schemas_accept_independent_quota_overrides_without_creating_runtime(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d).resolve()
            for schema in (1,2):
                for quotas in ({'samples_quota_bytes':3 << 30},
                               {'catalog_quota_bytes':384 << 20},
                               {'samples_quota_bytes':512 << 20,'catalog_quota_bytes':64 << 20}):
                    payload=dict(schema_version=schema,runtime_root=str(root/'missing'),
                                 memory_monitoring=dict(enabled=False,**quotas))
                    if schema==2:payload['enabled_platforms']=['android']
                    path=root/'server.json';path.write_text(json.dumps(payload))
                    configuration=ServerDeploymentConfiguration.load(path).memory_monitoring
                    self.assertEqual(configuration.samples_quota_bytes,quotas.get('samples_quota_bytes',2 << 30))
                    self.assertEqual(configuration.catalog_quota_bytes,quotas.get('catalog_quota_bytes',256 << 20))
            self.assertFalse((root/'missing').exists())

    def test_linux_disabled_does_not_import_native_and_enabled_refuses(self):
        import sys
        with patch('platform.system',return_value='Linux'):
            self.assertFalse(Configuration.parse({'enabled':False}).enabled)
            with self.assertRaisesRegex(ValueError,'unsupported on this OS'):
                Configuration.parse({'enabled':True})
            paths=RuntimePaths.from_root(Path('/private/tmp/fictional-memory-disabled'))
            monitor=MemoryMonitor(paths,'fiction',Configuration())
            with patch('subprocess.Popen',side_effect=AssertionError('must not spawn')):
                monitor.start()
                self.assertEqual(monitor.status()['capability'],'unsupported_os')
                self.assertEqual(monitor.status()['collection'],'disabled')
            self.assertFalse(paths.root.exists())


class DurationTests(unittest.TestCase):
    def test_threshold_boundary_gap_and_final_peak_second_pass(self):
        points=[point(0,200),point(1,300),point(2,300),point(3,200),point(7,400),
                point(8,400,complete=False),point(9,400),point(10,100)]
        s=Summary(200,250)
        for p in points:s.add(p)
        result=s.document()
        self.assertEqual(result['footprint']['peak_bytes'],400)
        self.assertEqual(result['footprint']['warning'],{'total_seconds':3,'longest_seconds':2})
        self.assertEqual(result['footprint']['limit'],{'total_seconds':3,'longest_seconds':2})
        self.assertEqual(result['valid_seconds'],4)
        self.assertEqual(result['unknown_seconds'],6)
        self.assertEqual(near_peak(iter(points),{'rss':400,'footprint':400})['rss']['total_seconds'],1)

    def test_switching_rate_clock_jump_and_invalid_members_do_not_bridge(self):
        s=Summary(5,8)
        for p in [point(0,10,interval=.25),point(.25,10,interval=.25),point(1,10,interval=1),
                  point(2,10,utc=100),point(3,10,utc=101),point(4,None,complete=False,utc=102)]:s.add(p)
        self.assertAlmostEqual(s.document()['valid_seconds'],1.25)
        self.assertAlmostEqual(s.document()['footprint']['limit']['longest_seconds'],1)

    def test_stage_boundaries_split_left_held_duration(self):
        s=Summary(100,200)
        add_clipped_interval(s,point(0,300),point(1,300),.2,.7)
        self.assertAlmostEqual(s.document()['footprint']['limit']['total_seconds'],.5)
        add_clipped_interval(s,point(1,300),point(5,300),1,5)
        self.assertEqual(s.document()['unknown_seconds'],4)
        self.assertAlmostEqual(s.document()['footprint']['limit']['longest_seconds'],.5)

    def test_group_peak_is_not_sum_of_member_high_water_marks(self):
        s=Summary(200,250)
        for p in [point(0,100),point(1,110),point(2,100)]:
            p['members']=[dict(lifetime_max_footprint=1000),dict(lifetime_max_footprint=2000)]
            s.add(p)
        self.assertEqual(s.document()['footprint']['peak_bytes'],110)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve()/'memory'
        self.config=Configuration()
        self.store=MonitorStore(self.root,'instance',self.config)
        self.addCleanup(self.store.close)
        self.reader=MonitorReader(self.root)

    def test_catalog_page_limit_uses_selected_budget_without_preallocating_it(self):
        page_size=self.store.db.execute('PRAGMA page_size').fetchone()[0]
        capacity=self.store.db.execute('PRAGMA max_page_count').fetchone()[0]*page_size
        self.assertGreater(capacity,100 << 20)
        self.assertLess(capacity,self.config.catalog_quota_bytes//2)
        custom=Configuration.parse(dict(enabled=False,samples_quota_bytes=32 << 20,
                                        catalog_quota_bytes=8 << 20))
        store=MonitorStore(self.root/'custom','custom',custom)
        self.addCleanup(store.close)
        capacity=store.db.execute('PRAGMA max_page_count').fetchone()[0]*page_size
        self.assertLess(capacity,4 << 20)
        self.assertLess(store.path.stat().st_size,1 << 20)

    def test_watermark_corrupt_prefix_and_streamed_exports(self):
        now=__import__('time').time()
        self.store.record(dict(id='task',kind='task',started=now,ended=now+4,status='complete',summary={},limitations=[]))
        self.store.append(point(1,100,utc=now+1));self.store.append(point(2,200,utc=now+2));self.store.flush()
        self.store.append(point(3,300,utc=now+3))
        self.assertEqual(len(list(self.reader.points('instance','task'))),2)
        self.store.flush()
        record=self.reader.record('task');self.assertEqual(record['instance'] if 'instance' in record else 'instance','instance')
        # Store's instance is trusted catalog ownership; records normally include it.
        record['instance']='instance';self.store.record(record);self.store.flush()
        for format in ('json','csv','html'):
            out=io.StringIO();export(self.reader,'task',format,out,until=now+4)
            self.assertGreater(len(out.getvalue()),50)
        path=self.store.samples/self.store.segment
        with path.open('r+b') as f:f.truncate(path.stat().st_size-2)
        self.assertEqual(list(self.reader.points('instance','task'))[-1]['reason'],'truncated_segment')

    def test_curve_keeps_spike_invalid_bucket_and_has_bounded_size(self):
        for i in range(6000):self.store.append(point(i/10,999999 if i==2222 else 100,complete=i!=4000))
        self.store.flush()
        curve=self.reader.curve('instance','task',0,600,100)
        self.assertLessEqual(len(curve['points']),100)
        self.assertEqual(max(p['rss'] or 0 for p in curve['points']),999999)
        self.assertTrue(any(not p['complete'] for p in curve['points']))

    def test_curve_decline_remains_continuous_but_real_gaps_split_runs(self):
        # Several seconds share an extrema bucket. The bucket's old maximum
        # must never replace the immediately previous raw sample for continuity.
        for i in range(10):
            self.store.append(point(i,100-i))
        self.store.append(point(10,0,complete=False))
        for i in range(11,16):
            self.store.append(point(i,100-i))
        for i in range(22,27):
            self.store.append(point(i,100-i))
        self.store.flush()
        points=self.reader.curve('instance','task',0,30,30)['points']
        runs=[{p['display_run'] for p in points if low<=p['utc']<high and p['complete']}
              for low,high in ((0,10),(11,16),(22,27))]
        self.assertEqual([len(run) for run in runs],[1,1,1])
        self.assertEqual(len(set.union(*runs)),3)
        self.assertTrue(any(not p['complete'] for p in points))

    def test_retention_keeps_summary_marks_absent_curve(self):
        old=__import__('time').time()-7*86400
        self.store.record(dict(id='task',instance='instance',kind='task',started=old,ended=old+1))
        self.store.append(point(1,1,utc=old));self.store.close_segment()
        self.store.enforce_quota()
        self.assertEqual(list(self.reader.points('instance','task')),[])
        self.assertIsNotNone(self.reader.record('task'))
        # Summary retained while the raw curve expires; never substitute all-zero points.
        self.assertIsNone(self.reader.range('instance')['earliest_available'])

    def test_quota_rolls_long_active_tasks_and_catalog_is_bounded(self):
        self.store.configuration=replace(self.config,samples_quota_bytes=32<<20,catalog_quota_bytes=8<<20)
        now=__import__('time').time()
        for i in range(5500):
            p=point(now+i/1000,100);p['padding']='x'*8000
            self.store.append(p)
        self.store.flush()
        total=sum(p.stat().st_size for p in self.store.samples.rglob('*.jsonl'))
        self.assertLessEqual(total,32<<20)
        self.assertGreater(self.store.evicted_bytes,0)
        self.assertGreater(self.reader.range('instance')['earliest_available'],now)

    def test_symlink_files_and_ancestors_are_refused(self):
        self.store.close_segment()
        outside=self.root.parent/'outside';outside.mkdir()
        link=self.root/'bad';link.symlink_to(outside,target_is_directory=True)
        with self.assertRaises(OSError):MonitorStore(link,'other',self.config)
        sample=self.store.samples/'instance'/'a.jsonl';sample.symlink_to(outside/'data')
        with self.assertRaises(OSError):self.store.enforce_quota()

    def test_writer_reservations_bound_overlapping_instances(self):
        config=replace(self.config,samples_quota_bytes=32<<20)
        self.store.configuration=config
        now=__import__('time').time()
        self.store.append(point(0,1,utc=now))
        writers=[]
        try:
            for index in range(3):
                writer=MonitorStore(self.root,'writer'+str(index),config);writers.append(writer)
                writer.append(dict(point(index+1,1,utc=now+index+1),instance=writer.instance))
            fifth=MonitorStore(self.root,'fifth',config);writers.append(fifth)
            with self.assertRaisesRegex(OSError,'quota_exhausted'):
                fifth.append(dict(point(5,1,utc=now+5),instance='fifth'))
            self.assertTrue(all(writer.file is not None for writer in writers[:3]))
            with self.assertRaisesRegex(OSError,'writer_already_active'):
                MonitorStore(self.root,'instance',config)
        finally:
            for writer in writers:writer.close()

    def test_corrupt_catalog_cannot_delete_outside_monitoring(self):
        sentinel=self.root.parent/'outside';sentinel.write_text('keep')
        self.store.db.execute('INSERT INTO segments VALUES(?,?,?,?,?,?)',('../../outside','instance',0,0,4,1))
        self.store.db.commit()
        with self.assertRaisesRegex(ValueError,'segment_identity'):
            self.store.enforce_quota()
        self.assertEqual(sentinel.read_text(),'keep')

    def test_catalog_budget_counts_rollback_space_and_evicts_summaries(self):
        self.store.configuration=replace(self.config,catalog_quota_bytes=8<<20)
        self.store.db.execute('PRAGMA max_page_count=960')
        now=__import__('time').time()
        for i in range(1100):
            self.store.record(dict(id='record'+str(i),kind='task',started=now+i,ended=now+i+1,
                                   extra='x'*7000))
            if i%30==0:
                total=sum(p.stat().st_size for p in self.root.glob('metrics.sqlite3*'))
                self.assertLessEqual(total,8<<20)
                self.store.flush()
        self.store.flush()
        with self.reader.database() as db:
            self.assertLess(db.execute('SELECT COUNT(*) FROM records').fetchone()[0],1100)

    def test_long_shared_activity_is_found_by_interval_overlap(self):
        now=__import__('time').time()
        self.store.record(dict(id='long',instance='instance',kind='activity',started=now-3600,ended=now+5))
        self.store.record(dict(id='past',instance='instance',kind='activity',started=now-3600,ended=now-10))
        self.store.flush()
        self.assertEqual([r['id'] for r in self.reader.list_records('activity',since=now,until=now+1)],['long'])

    def test_stage_without_an_actual_sample_has_no_invented_peak(self):
        from ioscoverage.memory.collector import Collector
        collector=Collector.__new__(Collector)
        collector.errors=[];collector.store=self.store
        estimated=Summary(100,200)
        add_clipped_interval(estimated,point(0,300),point(1,300),.2,.3)
        collector.spans={'stage':dict(id='stage',kind='stage',task='task',started=0,status='recording',
                                      _summary=estimated,_sampled=Summary(100,200))}
        collector.end_span('stage',1)
        self.store.flush()
        stage=self.reader.record('stage')
        self.assertEqual(stage['status'],'not_collected')
        self.assertIsNone(stage['summary'])
        self.assertEqual(collector.errors,[])

    def test_writer_faults_are_visible_monitor_health(self):
        from ioscoverage.memory.collector import Collector
        collector=Collector.__new__(Collector)
        collector.errors=[];collector.store=__import__('unittest.mock',fromlist=['Mock']).Mock()
        for error in (PermissionError('unwritable'),OSError(28,'full'),sqlite3.OperationalError('full')):
            def fail():raise error
            self.assertIsNone(collector.persist(fail))
        self.assertIn('storage_failed',collector.errors)

    def test_storage_failure_does_not_throw_into_sender(self):
        import socket
        a,b=socket.socketpair(socket.AF_UNIX,socket.SOCK_DGRAM)
        self.addCleanup(a.close);self.addCleanup(b.close)
        sender=EventSender(a,'instance');b.close()
        self.assertFalse(sender.send('span_start',span='x',label='example'))
        self.assertGreater(sender.lost,0)
        self.assertFalse(sender.send('facts',values={'huge':'x'*5000}))
        self.assertNotIn('COVERAGE_MEMORY_STAGE_FD',clean_environment({'COVERAGE_MEMORY_STAGE_FD':'3'}))
