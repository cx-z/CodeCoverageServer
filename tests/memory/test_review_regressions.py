"""Regressions for retained-history cost, interrupted state, sources and exports."""
import io
import json
import os
import tempfile
import time
import unittest
from dataclasses import asdict
from pathlib import Path
from unittest.mock import Mock, patch

from ioscoverage.memory.collector import Collector
from ioscoverage.memory.config import MemoryMonitoringConfiguration
from ioscoverage.memory.cycles import CycleMemoryView
from ioscoverage.memory.export import detail, export
from ioscoverage.memory.reader import MonitorReader
from ioscoverage.memory.status import observation_state
from ioscoverage.memory.store import MonitorStore
from ioscoverage.memory.summary import Summary


class HistoryReviewTests(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name).resolve()/'memory'
        self.config=MemoryMonitoringConfiguration()
        self.store=MonitorStore(self.root,'instance',self.config);self.addCleanup(lambda:self.store.close())
        self.reader=MonitorReader(self.root);self.base=time.time()-1000
        self.store.record(dict(id='instance',kind='instance',started=self.base,updated=time.time(),
                               status='recording',configuration=asdict(self.config)))

    def task(self,identity,index=0,**changes):
        summary=Summary(self.config.warning_bytes,self.config.limit_bytes)
        for t in (0,1):
            summary.add(dict(mono=t,utc=self.base+index*2+t,interval=1,complete=True,rss=100,footprint=90))
        record=dict(id=identity,instance='instance',kind='task',cycle='cycle',started=self.base+index*2,
                    ended=self.base+index*2+1,status='complete',result='success_recomputed',round=1,
                    summary=summary.document(),project='Example',platform='ios')
        record.update(changes);self.store.record(record)
        return record

    def test_chronological_cursor_uses_index_and_navigation_is_only_one_page(self):
        for index in range(205):self.task('execution'+str(index).zfill(3),index)
        self.store.flush()
        with self.reader.database() as db:
            plan=db.execute("EXPLAIN QUERY PLAN SELECT started,id,payload FROM records WHERE kind='task' AND (started,id)>(?,?) ORDER BY started,id LIMIT 100",(self.base,'')).fetchall()
        self.assertTrue(any('record_scan' in row[-1] for row in plan),plan)
        self.assertFalse(any('TEMP B-TREE' in row[-1] for row in plan),plan)
        view=CycleMemoryView(self.reader)
        with patch.object(view,'_attempts',side_effect=AssertionError('list must not build navigation')):
            page=view.list()
        self.assertEqual(page['cycles'][0]['attempt_count'],205)
        result=CycleMemoryView(self.reader).detail('cycle',attempt_offset=200)
        self.assertEqual(len(result['attempts']),5)
        self.assertEqual(result['attempts'][0]['id'],'execution004')

    def test_equal_start_times_do_not_skip_cursor_rows(self):
        for index in range(205):self.task('same'+str(index).zfill(3),0)
        self.store.flush()
        self.assertEqual(CycleMemoryView(self.reader).list()['cycles'][0]['attempt_count'],205)

    def test_writer_reopen_adds_scan_index_without_changing_records(self):
        expected=self.task('execution');self.store.flush()
        self.store.db.execute('DROP INDEX record_scan');self.store.db.commit()
        other=MonitorStore(self.root,'upgrade',self.config)
        try:
            self.assertEqual(self.reader.record('execution'),expected)
            with self.reader.database() as db:
                self.assertIn('record_scan',{r[1] for r in db.execute('PRAGMA index_list(records)')})
        finally:other.close()

    def test_interrupted_record_has_unknown_end_and_cannot_override_later_success(self):
        stopped=self.task('old',ended=None,result=None,status='interrupted',observation_updated=self.base+1)
        self.task('new',2);self.store.flush()
        value=CycleMemoryView(self.reader).detail('cycle')
        self.assertEqual(value['active_attempts'],0)
        self.assertEqual(value['unknown_attempts'],1)
        self.assertEqual(value['result'],'success_recomputed')
        self.assertIsNone(value['ended'])
        self.assertIsNone(self.reader.record('old')['ended'])
        exported=detail(self.reader,'old')
        self.assertEqual(exported['observation_state'],'interrupted')
        self.assertEqual(exported['observed_until'],stopped['observation_updated'])

    def test_reconcile_without_an_end_never_means_live_analysis(self):
        self.task('recording',ended=None,result=None,status='recording',observation_updated=self.base+1)
        self.store.flush()
        # Same-instance reopen is exercised after releasing its writer.
        self.store.close();self.store=MonitorStore(self.root,'instance',self.config)
        record=self.reader.record('recording')
        self.assertEqual(record['status'],'interrupted')
        self.assertIsNone(record['ended'])
        self.assertEqual(CycleMemoryView(self.reader).list()['cycles'][0]['active_attempts'],0)

    def test_only_fresh_nonorphan_observation_is_presented_as_live(self):
        record=dict(status='recording',started=1)
        for instance in ({},{'status':'complete','updated':100},{'status':'recording','updated':10},
                         {'status':'recording','updated':100,'orphan':True}):
            self.assertEqual(observation_state(record,instance,now=100),'interrupted')
        self.assertEqual(observation_state(record,{'status':'recording','updated':99},now=100),'recording')
        self.assertEqual(observation_state(dict(record,status='interrupted'),{'status':'recording','updated':99},now=100),'interrupted')

    def test_html_and_reader_break_at_wall_clock_discontinuities(self):
        self.task('execution',ended=self.base+102)
        for mono,utc in ((0,0),(1,100),(2,101)):
            self.store.append(dict(type='sample',id='execution',instance='instance',mono=mono,utc=self.base+utc,
                                   interval=1,complete=True,rss=100,footprint=90,members=[]))
        self.store.flush()
        output=io.StringIO();export(self.reader,'execution','html',output)
        # Exactly one valid interval (after the jump), with one path per metric.
        self.assertEqual(output.getvalue().count('<path fill="none" stroke='),2)
        runs={p['display_run'] for p in self.reader.curve('instance','execution',self.base,self.base+102)['points']}
        self.assertEqual(len(runs),2)

    def test_raw_reads_batch_opens_and_close_descriptors_before_yield(self):
        for index in range(2000):
            self.store.append(dict(type='sample',id='execution',instance='instance',mono=index,utc=self.base+index,
                                   interval=1,complete=True,rss=100,footprint=90,members=[]))
        self.store.flush()
        from ioscoverage.memory import reader as module
        real_open=module.safe_file
        opened=[]
        def checked_open(*args,**kwargs):
            fd=real_open(*args,**kwargs);opened.append(fd);return fd
        with patch.object(module,'safe_file',side_effect=checked_open):
            points=self.reader.points('instance','execution')
            count=0
            for point in points:
                count+=1
                with self.assertRaises(OSError):os.fstat(opened[-1])
            self.assertEqual(count,2000)
        self.assertLess(len(opened),30)

    def test_block_boundary_and_missing_tail_preserve_valid_prefix(self):
        for index in range(120):
            self.store.append(dict(type='sample',id='execution',instance='instance',mono=index,utc=self.base+index,
                                   interval=1,complete=True,rss=100,footprint=90,members=[],padding='x'*1100))
        self.store.flush()
        self.assertEqual(len(list(self.reader.points('instance','execution'))),120)
        path=self.store.samples/self.store.segment
        with path.open('r+b') as stream:stream.truncate(path.stat().st_size-5)
        points=list(self.reader.points('instance','execution'))
        self.assertEqual(len([p for p in points if p['type']=='sample']),119)
        self.assertEqual(points[-1]['reason'],'truncated_segment')

    def test_eviction_between_blocks_is_visible_without_a_pinned_file(self):
        for index in range(2000):
            self.store.append(dict(type='sample',id='execution',instance='instance',mono=index,utc=self.base+index,
                                   interval=1,complete=True,rss=100,footprint=90,members=[]))
        self.store.close_segment()
        points=self.reader.points('instance','execution')
        self.assertEqual(next(points)['type'],'sample')
        (self.store.samples/self.store.segment).unlink()
        remaining=list(points)
        self.assertEqual(remaining[-1]['reason'],'quota_eviction_during_read')
        self.assertLess(len(remaining),2000)


class SourceReviewTests(unittest.TestCase):
    def collector(self):
        collector=Collector.__new__(Collector)
        collector.configuration=MemoryMonitoringConfiguration();collector.instance='instance'
        collector.tasks={};collector.spans={};collector.sources={};collector.source_tasks={}
        collector.errors=[];collector.lost=0;collector.invalid=0;collector.orphan=False
        collector.store=Mock();collector.reader=Mock();collector.reader.range.return_value={'earliest_available':None}
        collector.sample_task=Mock();collector.finalizations={}
        return collector

    def worker(self,collector,identity):
        collector.tasks[identity]=dict(token='token',record=dict(id=identity,started=1),
                                       summary=Summary(2e9,2.5e9),first=None,last=None,
                                       first_sample=None,unresolved_seconds=0)

    def event(self,worker,sequence,kind='facts',**values):
        return dict(v=1,source='source-'+worker,seq=sequence,task=worker,token='token',
                    kind=kind,mono=sequence,utc=sequence,values={},**values)

    def test_more_than_128_completed_workers_do_not_exhaust_sources(self):
        collector=self.collector()
        for index in range(260):
            identity='worker'+str(index);self.worker(collector,identity)
            collector.dispatch(self.event(identity,1),'stage')
            collector.dispatch(self.event(identity,2),'stage')
            collector.finish(identity,'success_recomputed',ended=3)
            self.assertNotIn('source-'+identity,collector.sources)
            self.assertNotIn('source-'+identity,collector.source_tasks)
        self.assertEqual(collector.lost,0)
        self.assertNotIn('event_source_tracking_limit',collector.errors)
        self.assertEqual(collector.sources,{})

    def test_untracked_source_does_not_create_fake_loss_or_close_outer_stage(self):
        collector=self.collector();self.worker(collector,'worker')
        collector.sources={str(i):1 for i in range(128)}
        collector.dispatch(self.event('worker',1,'span_start',span='outer',label='outer'),'stage')
        collector.dispatch(self.event('worker',2),'stage')
        self.assertEqual(collector.lost,0)
        self.assertIn('outer',collector.spans)
        self.assertIn('event_source_tracking_limit',collector.errors)
        collector.sources.pop('0')
        collector.dispatch(self.event('worker',3),'stage')
        self.assertEqual(collector.lost,0)
        self.assertIn('outer',collector.spans)
        self.assertEqual(collector.sources['source-worker'],3)

    def test_real_known_gap_closes_previous_spans_before_starting_new_span(self):
        collector=self.collector();self.worker(collector,'worker')
        collector.dispatch(self.event('worker',1,'span_start',span='outer',label='outer'),'stage')
        collector.dispatch(self.event('worker',3,'span_start',span='new',label='new'),'stage')
        self.assertEqual(collector.lost,1)
        self.assertNotIn('outer',collector.spans)
        self.assertIn('new',collector.spans)

    def test_late_or_unauthorized_packets_cannot_recreate_retired_sources(self):
        collector=self.collector();self.worker(collector,'worker')
        collector.dispatch(self.event('worker',1),'stage')
        collector.finish('worker','success_recomputed',ended=3)
        collector.dispatch(self.event('worker',2),'stage')
        self.assertNotIn('source-worker',collector.sources)
        self.assertEqual(collector.lost,0)
        self.worker(collector,'other')
        event=self.event('other',10);event['token']='wrong'
        collector.dispatch(event,'stage')
        self.assertNotIn('source-other',collector.sources)
        self.assertEqual(collector.lost,0)
