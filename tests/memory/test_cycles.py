"""Cycle projection is presentation-only; execution evidence remains unchanged."""
import hashlib
import tempfile
import time
import unittest
from dataclasses import asdict, replace
from pathlib import Path

from ioscoverage.memory.config import MemoryMonitoringConfiguration
from ioscoverage.memory.cycles import CycleMemoryView
from ioscoverage.memory.reader import MonitorReader
from ioscoverage.memory.store import MonitorStore
from ioscoverage.memory.summary import Summary


class CycleMemoryTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name).resolve()/'memory'
        self.config=replace(MemoryMonitoringConfiguration(),warning_bytes=200,limit_bytes=250)
        self.store=MonitorStore(self.root,'instance',self.config);self.addCleanup(self.store.close)
        self.reader=MonitorReader(self.root);self.base=time.time()
        self.store.record(dict(id='instance',kind='instance',started=self.base,configuration=asdict(self.config)))

    def task(self,identity,start,end,value,cycle='cycle_a',store=None,result='success_recomputed',invalid=()):
        store=store or self.store
        summary=Summary(200,250)
        for t in range(start,end+1):
            point=dict(type='sample',instance=store.instance,id=identity,utc=self.base+t,mono=t,
                       interval=1,complete=True,rss=value,footprint=value,members=[])
            if t in invalid:point.update(complete=False,rss=None,footprint=None)
            store.append(point);summary.add(point)
        record=dict(id=identity,instance=store.instance,kind='task',cycle=cycle,project='Example',platform='ios',
                    started=self.base+start,ended=self.base+end,status='complete',result=result,round=1,generation=start+1,
                    summary=summary.document(),facts=dict(build_count=2,run_count=10+start))
        store.record(record);store.flush()
        return record

    def test_sequential_executions_form_one_cycle_without_adding_peaks_or_facts(self):
        self.task('a',0,2,300);self.task('b',5,7,400)
        self.task('external',3,4,99999,cycle='other')
        before=hashlib.sha256((self.store.samples/self.store.segment).read_bytes()).hexdigest()
        page=CycleMemoryView(self.reader).list()
        self.assertEqual(page['total'],2)
        detail=CycleMemoryView(self.reader).detail('cycle_a')
        self.assertEqual(detail['attempt_count'],2)
        self.assertEqual(detail['summary']['rss']['peak_bytes'],400)
        self.assertEqual(detail['summary']['footprint']['limit'],dict(total_seconds=4,longest_seconds=2))
        self.assertEqual(detail['facts']['run_count'],15)
        self.assertEqual(detail['analysis_seconds'],4)
        self.assertEqual(detail['unobserved_seconds'],3)
        self.assertEqual(detail['raw_points_missing'],0)
        self.assertEqual({p['id'] for p in detail['curve']['points']},{'a','b'})
        self.assertEqual(len({p['display_run'] for p in detail['curve']['points']}),2)
        self.assertTrue(all(p['rss']>0 for p in detail['curve']['points']))
        self.assertEqual(before,hashlib.sha256((self.store.samples/self.store.segment).read_bytes()).hexdigest())
        self.assertEqual(self.reader.record('a')['summary']['rss']['peak_bytes'],300)

    def test_grouping_precedes_cycle_and_execution_pagination(self):
        for i in range(105):self.task('a'+str(i).zfill(3),i*2,i*2+1,100)
        self.task('other',300,301,300,cycle='cycle_b')
        first=CycleMemoryView(self.reader).list(limit=1)
        second=CycleMemoryView(self.reader).list(limit=1,offset=1)
        self.assertEqual(first['total'],2)
        self.assertEqual(first['cycles'][0]['id'],'cycle_b')
        self.assertEqual(second['cycles'][0]['attempt_count'],105)
        detail=CycleMemoryView(self.reader).detail('cycle_a',attempt_offset=100)
        self.assertEqual(len(detail['attempts']),5)
        self.assertEqual(detail['attempt_count'],105)
        self.assertEqual(detail['curve']['source_points'],210)

    def test_restarts_and_equal_monotonic_times_preserve_both_instances(self):
        self.task('a',0,1,300);self.store.close_segment()
        other=MonitorStore(self.root,'restart',self.config);self.addCleanup(other.close)
        other.record(dict(id='restart',kind='instance',started=self.base+10,configuration=asdict(self.config)))
        self.base+=10
        self.task('b',0,1,400,store=other)
        detail=CycleMemoryView(self.reader).detail('cycle_a')
        self.assertEqual(detail['attempt_count'],2)
        self.assertEqual(len(detail['curve']['points']),4)
        self.assertEqual(len({p['display_run'] for p in detail['curve']['points']}),2)
        self.assertEqual(detail['summary']['rss']['peak_bytes'],400)

    def test_overlaps_never_masquerade_as_a_synchronized_cycle_total(self):
        self.task('a',0,4,300);self.task('b',2,6,400)
        detail=CycleMemoryView(self.reader).detail('cycle_a')
        self.assertTrue(detail['overlaps'])
        self.assertIsNone(detail['summary']['rss']['peak_bytes'])
        self.assertIsNone(detail['summary']['rss']['limit']['total_seconds'])
        self.assertTrue(any(not p['complete'] for p in detail['curve']['points']))
        self.assertEqual(self.reader.record('a')['summary']['rss']['peak_bytes'],300)

    def test_retention_stays_visible_without_losing_summary(self):
        self.task('a',0,2,300)
        self.store.close_segment()
        with self.reader.database() as db:names=[r[0] for r in db.execute('SELECT name FROM segments')]
        for name in names:(self.store.samples/name).unlink()
        detail=CycleMemoryView(self.reader).detail('cycle_a')
        self.assertEqual(detail['summary']['rss']['peak_bytes'],300)
        self.assertEqual(detail['curve']['points'],[])
        self.assertEqual(detail['raw_points_missing'],3)
        self.assertTrue(detail['curve']['gaps'])

    def test_invalid_samples_are_not_zero_filled_or_bridged(self):
        self.task('a',0,4,300,invalid=(2,))
        detail=CycleMemoryView(self.reader).detail('cycle_a')
        points=detail['curve']['points']
        self.assertTrue(any(not p['complete'] and p['rss'] is None for p in points))
        self.assertGreater(len({p['display_run'] for p in points}),1)
        self.assertEqual(detail['summary']['valid_seconds'],2)

    def test_filters_apply_to_matching_executions_and_mixed_thresholds_are_unknown(self):
        self.task('a',0,1,300,result='failed');self.task('b',2,3,400)
        filtered=CycleMemoryView(self.reader).detail('cycle_a',result='failed')
        self.assertEqual(filtered['attempt_count'],1)
        self.assertEqual(filtered['summary']['rss']['peak_bytes'],300)
        self.store.close_segment()
        other=MonitorStore(self.root,'changed',self.config);self.addCleanup(other.close)
        other.record(dict(id='changed',kind='instance',started=self.base+10,
                          configuration=dict(warning_bytes=500,limit_bytes=600)))
        self.task('c',5,6,550,store=other)
        detail=CycleMemoryView(self.reader).detail('cycle_a')
        self.assertTrue(detail['mixed_thresholds'])
        self.assertIsNone(detail['thresholds'])
        self.assertIsNone(detail['summary']['rss']['warning']['total_seconds'])
        with self.assertRaises(ValueError):CycleMemoryView(self.reader).list(since='nan')
