"""Private independent collector entry point. Owns no business lease or signals."""

import argparse
import json
import os
import selectors
import sqlite3
import signal
import socket
import tempfile
import time
from .clock import monotonic
from dataclasses import asdict
from pathlib import Path

from .config import MemoryMonitoringConfiguration
from .files import write_json
from .native import DarwinMetrics
from .reader import MonitorReader
from .sampling import GroupSampler, process_point
from .store import MonitorStore
from .summary import Summary, merge_summaries, add_clipped_interval

VERSION = 'memory-monitor/1'


class Collector:
    """All mutable collection state is confined to this event loop."""
    def __init__(self, snapshot, control, events):
        self.snapshot = snapshot
        self.instance = snapshot['instance']
        self.configuration = MemoryMonitoringConfiguration.parse(snapshot['configuration'])
        self.native = DarwinMetrics()
        self.parent = self.native.identity(snapshot['parent_pid'])
        self.control = control
        self.events = events
        self.selector = selectors.DefaultSelector()
        for sock, label in ((control, 'control'), (events, 'stage')):
            sock.setblocking(False)
            self.selector.register(sock, selectors.EVENT_READ, label)
        self.store = MonitorStore(Path(snapshot['root']), self.instance, self.configuration)
        self.reader = MonitorReader(self.store.root)
        self.tasks = {}
        self.finalizations = {}
        self.spans = {}
        self.sources = {}
        self.source_tasks = {}
        self.lost = 0
        self.invalid = 0
        self.errors = ['collector_restart_gap'] if snapshot.get('restart') else []
        self.stopping = False
        self.orphan = False
        self.last_main = self.last_host = self.last_heartbeat = self.last_quota = 0
        self.started = time.time()
        self.main_birth = self.parent['start']
        self.self_birth = self.native.identity(os.getpid())['start']
        self.auxiliary = {}
        self.mode = 0
        self.slow_scans = 0
        self.latest = {}
        self.cpu_baseline = None
        self._local_directory = tempfile.TemporaryDirectory(prefix='cov-memory-', dir=str(Path('/tmp').resolve()))
        self.local = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.local.bind(self._local_directory.name + '/control')
        os.chmod(self._local_directory.name + '/control', 0o600)
        self.local.setblocking(False)
        self.selector.register(self.local, selectors.EVENT_READ, 'local')
        write_json(self.store.root / 'active.json', {'instance': self.instance,
                   'socket': self.local.getsockname(), 'parent_pid': self.parent['pid'],
                   'parent_start': self.main_birth, 'collector_pid': os.getpid(), 'started': self.started})

    def error(self, reason):
        if reason not in self.errors:
            self.errors = (self.errors + [reason])[-20:]

    def persist(self, function, *args):
        try:
            return function(*args)
        except (OSError, ValueError, TypeError, sqlite3.Error):
            self.error('storage_failed')
            try:
                self.store.db.rollback()
            except Exception:
                pass
            return None

    def register(self, event):
        identity = event['id']
        if identity in self.tasks:
            return
        if len(self.tasks) >= 16:
            self.error('task_limit')
            return
        value = dict(event['record'], id=identity, kind='task', instance=self.instance,
                     status='recording', diagnostic=None,
                     limitations=['sampling_approximation_not_strict_limit', 'short_lived_processes_may_be_missed',
                                  'startup_and_exit_blind_spots', 'preflight_not_collected'])
        try:
            birth = self.native.identity(value['pgid'])['start']
            value['leader_start'] = birth
        except OSError:
            value['leader_start'] = None
            value['registration_identity_unreadable'] = True
        old = self.reader.record(identity)
        if old:
            value['restart_gap'] = True
            value['prior_summary'] = old.get('summary')
            value['prior_observation_updated'] = old.get('observation_updated')
        tracker = GroupSampler(self.native, value['pgid'], value.get('leader_start'))
        self.tasks[identity] = dict(record=value, token=event['token'], tracker=tracker,
                                    summary=Summary(self.configuration.warning_bytes, self.configuration.limit_bytes),
                                    due=0, first=None, last=None, first_sample=None, previous=None, unresolved_seconds=0.0)
        self.last_main = 0
        self.persist(self.store.record, value)

    def finish(self, identity, result, ended=None):
        self.last_main = 0
        task = self.tasks.get(identity)
        if task is None:
            return
        self.sample_task(identity, task)
        record = task['record']
        record.update(ended=ended or time.time(), result=result,
                      summary=merge_summaries(record.get('prior_summary'), task['summary'].document()), diagnostic=None,
                      status='degraded' if self.errors or self.lost or record.get('restart_gap') or task['summary'].valid_points != task['summary'].points else 'complete')
        if result == 'observation_stopped':
            record['status'] = 'interrupted'
        if self.orphan:
            record.update(status='interrupted', owner='orphan_unknown')
        record['start_blind_seconds'] = None if task['first'] is None else max(0, task['first'] - record['started'])
        record['exit_blind_seconds'] = None if task['last'] is None else max(0, record['ended'] - task['last'])
        record['event_loss_count'] = self.lost
        record['unresolved_stage_fraction'] = (task['unresolved_seconds']/task['summary'].valid_seconds
                                                if task['summary'].valid_seconds else None)
        self.persist(self.store.flush)
        available = self.reader.range(self.instance)
        full_curve = available['earliest_available'] is not None and task['first_sample'] is not None and available['earliest_available'] <= task['first_sample'] and not record.get('restart_gap') and 'storage_failed' not in self.errors
        record['curve_complete'] = full_curve
        record['near_peak_scope'] = 'whole_retained_curve' if full_curve else 'unavailable_due_to_gap_or_eviction'
        record['near_peak'] = None
        if full_curve and len(self.finalizations) < 16:
            summaries = {}
            for name in ('rss','footprint'):
                summary = Summary(1,1)
                peak = record['summary'][name]['peak_bytes']
                summary.thresholds['warning'] = peak*.9 if peak is not None else float('inf')
                summaries[name] = summary
            record['near_peak_scope'] = 'pending_streaming_finalization'
            self.finalizations[identity] = dict(record=record, summaries=summaries,
                points=iter(self.reader.points(self.instance, identity, record['started'], record['ended'])),
                first_sample=task['first_sample'], failed=False)
        elif full_curve:
            record['near_peak_scope'] = 'unavailable_finalization_queue_limit'
            self.error('finalization_queue_limit')
        for span_id, stage in list(self.spans.items()):
            if stage.get('task') == identity:
                self.end_span(span_id, record['ended'], incomplete=True)
        self.persist(self.store.record, record)
        self.persist(self.store.flush)
        del self.tasks[identity]
        # Worker sources are scoped to this execution. Queued late packets are
        # rejected by the task/token gate, so they cannot recreate retired state.
        for source,owner in list(self.source_tasks.items()):
            if owner == identity:
                self.source_tasks.pop(source,None)
                self.sources.pop(source,None)

    def finalize_batch(self):
        """Bound the second pass so a long completed curve never stalls live sampling."""
        began = monotonic()
        for identity, job in list(self.finalizations.items()):
            for _ in range(256):
                try:
                    point = next(job['points'])
                    if point.get('type') == 'gap':
                        job['failed'] = True
                    elif point.get('type') == 'sample':
                        for summary in job['summaries'].values():
                            summary.add(point)
                except StopIteration:
                    record = job['record']
                    available = self.reader.range(self.instance)['earliest_available']
                    if job['failed'] or available is None or available > job['first_sample']:
                        record['near_peak_scope'] = 'unavailable_due_to_gap_or_eviction'
                        record['curve_complete'] = False
                    else:
                        record['near_peak'] = {m:s.document()[m]['warning'] for m,s in job['summaries'].items()}
                        record['near_peak_scope'] = 'whole_retained_curve'
                    self.persist(self.store.record, record)
                    self.persist(self.store.flush)
                    del self.finalizations[identity]
                    break
                except (OSError, ValueError, sqlite3.Error):
                    job['failed'] = True
                    job['points'] = iter(())
                if monotonic()-began > .01:
                    return

    def end_span(self, identity, ended, incomplete=False, end_mono=None):
        stage = self.spans.get(identity)
        if stage is None:
            return
        if stage.get('task') and not incomplete and end_mono is not None:
            stage['_ended_mono'] = end_mono
            stage['_ended_utc'] = ended
            return  # Wait for the next real sample to validate the final interval.
        self.spans.pop(identity, None)
        summary = stage.pop('_summary', None)
        sampled = stage.pop('_sampled', None)
        stage.pop('_ended_mono', None)
        ended = stage.pop('_ended_utc', ended)
        stage.update(ended=ended, status='interrupted' if incomplete else 'complete')
        if summary:
            stage['summary'] = summary.document()
            stage['sampled_points'] = sampled.points
            stage['summary']['points'] = sampled.points
            stage['summary']['valid_points'] = sampled.valid_points
            if sampled.valid_points == 0:
                stage['status'] = 'not_collected'
                stage['summary'] = None
            else:
                actual = sampled.document()
                for metric in ('rss','footprint'):
                    for key in ('peak_bytes','peak_at','peak_members'):
                        stage['summary'][metric][key] = actual[metric][key]
                stage['duration_rule'] = 'left_hold_clipped_at_stage_boundaries'
        self.persist(self.store.record, stage)

    def stage(self, event):
        task_id = event.get('task')
        if task_id:
            task = self.tasks.get(task_id)
            if task is None or event.get('token') != task['token']:
                self.invalid += 1
                return
        kind = event['kind']
        if kind == 'span_start':
            if len(self.spans) >= 128 or len(str(event.get('label', ''))) > 96:
                self.error('span_limit')
                return
            record = dict(id=event['span'], kind='stage' if task_id else 'activity', task=task_id,
                          instance=self.instance, label=event['label'], started=event['utc'],
                          started_mono=event['mono'], status='recording', thread=event.get('thread'), source=event.get('source'))
            self.persist(self.store.record, record)
            record['_summary'] = Summary(self.configuration.warning_bytes, self.configuration.limit_bytes) if task_id else None
            record['_sampled'] = Summary(self.configuration.warning_bytes, self.configuration.limit_bytes) if task_id else None
            self.spans[record['id']] = record
            self.last_main = 0
        elif kind == 'span_end':
            stage = self.spans.get(event.get('span'))
            if stage and stage.get('task') == task_id:
                self.end_span(event['span'], event['utc'], end_mono=event['mono'])
        elif kind == 'facts' and task_id:
            values = event.get('values', {})
            allowed = {'build_count', 'run_count', 'history_build_count', 'payload_bytes', 'export_bytes',
                       'reused', 'input_fingerprint', 'tool_fingerprint', 'project', 'platform', 'engine'}
            # project/platform are pinned by the parent's trusted DB/registry context.
            allowed -= {'project', 'platform', 'engine'}
            self.tasks[task_id]['record'].setdefault('facts', {}).update({k:v for k,v in values.items() if k in allowed})
        elif kind == 'counter':
            label = event.get('label')
            if label in ('report_hot_hit', 'report_future_wait'):
                self.latest[label] = self.latest.get(label, 0) + 1

    def diagnostic(self, identity, seconds, requester):
        if type(seconds) is not int or not 1 <= seconds <= 900 or identity not in self.tasks:
            raise ValueError('diagnostic_requires_active_task_and_1_to_900_seconds')
        task = self.tasks[identity]
        # Repeated requests cannot indefinitely extend the original diagnostic lease.
        if task['record'].get('diagnostic'):
            raise ValueError('diagnostic_already_active')
        task['record']['diagnostic'] = {'started': time.time(), 'expires': time.time()+seconds,
                                       'until_mono': monotonic()+seconds, 'requester': requester,
                                       'interval_ms': 250}
        task['due'] = 0
        self.persist(self.store.record, task['record'])
        return task['record']['diagnostic']

    def dispatch(self, event, channel):
        if event.get('v') != 1:
            raise ValueError('event_version')
        kind = event.get('kind')
        if channel == 'control':
            if event.get('instance') != self.instance:
                raise ValueError('wrong_instance')
        else:
            if kind not in ('span_start', 'span_end', 'facts', 'counter'):
                raise ValueError('stage_only')
            task = self.tasks.get(event.get('task'))
            if task is None or event.get('token') != task['token']:
                self.invalid += 1
                return
        # Detect known sequence gaps before applying the new event. A valid
        # new span_start establishes a fresh boundary after a preceding loss.
        source = str(event.get('source', ''))
        previous = self.sources.get(source)
        sequence = event.get('seq', 0)
        tracked = source in self.sources or len(self.sources) < 128
        if tracked:
            if previous is None and sequence > 1:
                self.error('event_source_prefix_unobserved')
            if previous is not None and sequence > previous + 1:
                self.lost += sequence - previous - 1
                for identity, stage in list(self.spans.items()):
                    if stage.get('source') == source:
                        self.end_span(identity, event['utc'], incomplete=True)
            self.sources[source] = max(previous or 0, sequence)
            self.source_tasks[source] = event.get('task') if channel != 'control' else None
        else:
            # No baseline is retained for this source. Report tracking quality,
            # not fictitious packet loss on every event after its first one.
            self.error('event_source_tracking_limit')
        if channel == 'control':
            if kind == 'register':
                self.register(event)
            elif kind == 'finish':
                self.finish(event['id'], event['result'], event.get('ended'))
            elif kind == 'stop':
                self.stopping = True
            elif kind == 'diagnostic':
                self.diagnostic(event['id'], event['seconds'], 'admin_session')
            else:
                self.stage(event)
        else:
            self.stage(event)

    def sample_task(self, identity, task):
        now = monotonic()
        diagnostic = task['record'].get('diagnostic')
        if diagnostic and now >= diagnostic['until_mono']:
            task['record'].setdefault('diagnostic_history', []).append(diagnostic)
            task['record']['diagnostic_history'] = task['record']['diagnostic_history'][-10:]
            task['record']['diagnostic'] = diagnostic = None
        interval = .25 if diagnostic else self.configuration.active_interval_ms / 1000
        interval *= 2 if self.mode >= 2 else 1
        try:
            point = task['tracker'].sample(interval, detailed=self.mode == 0)
        except (OSError, ValueError):
            point = dict(type='sample', mono=now, utc=time.time(), interval=interval,
                         scan_seconds=0, complete=False, rss=None, footprint=None, members=[],
                         reasons=['native_sampling_failed'])
            self.error('native_sampling_failed')
        point['late_seconds'] = max(0, now-task['due']) if task['due'] else 0
        point['actual_interval_seconds'] = point['mono']-task['previous']['mono'] if task['previous'] else None
        point.update(id=identity, instance=self.instance,
                     overlap_tasks=len(self.tasks), overlap_activities=sum(not s.get('task') for s in self.spans.values()),
                     stages=[s['label'] for s in self.spans.values() if s.get('task') == identity][:32])
        if point['complete']:
            task['first'] = task['first'] or point['utc']
            task['last'] = point['utc']
        if task['first_sample'] is None and task['record'].get('restart_gap'):
            point['complete'] = False
            point['reasons'].append('collector_restart_gap')
            task['summary'].unknown_seconds += max(0, point['utc'] - (task['record'].get('prior_observation_updated') or point['utc']))
        task['first_sample'] = task['first_sample'] or point['utc']
        previous = task['previous']
        if previous and previous.get('complete') and point.get('complete'):
            delta = point['mono']-previous['mono']
            labels = previous.get('stages', [])
            if 0 < delta <= 2*previous['interval'] and not any(label not in (
                    'orchestration','worker_startup_and_execution','android_python_unclassified') for label in labels):
                task['unresolved_seconds'] += delta
        task['summary'].add(point)
        for stage_id, stage in list(self.spans.items()):
            if stage.get('task') == identity:
                if stage['started_mono'] <= point['mono'] <= stage.get('_ended_mono',point['mono']):
                    stage['_sampled'].add(point)
                add_clipped_interval(stage['_summary'], task['previous'], point,
                                     stage['started_mono'], stage.get('_ended_mono', point['mono']))
                if stage.get('_ended_mono') is not None:
                    self.end_span(stage_id, stage['_ended_utc'])
        task['previous'] = point
        if task['record'].get('restart_gap') and task['first_sample'] == point['utc']:
            point['restart_gap'] = True
        self.persist(self.store.append, point)
        task['due'] = now + interval
        if point['scan_seconds'] > .025:
            self.slow_scans += 1
        else:
            self.slow_scans = max(0, self.slow_scans - 1)
        if self.slow_scans >= 5:
            self.mode = min(2, self.mode + 1)
            self.error('sampling_budget_degraded')
            self.slow_scans = 0

    def sample_main(self, now):
        active = bool(self.tasks or self.spans)
        interval = (self.configuration.active_interval_ms if active else self.configuration.idle_interval_ms) / 1000
        for identity, pid, birth in ((self.instance+'_main', self.parent['pid'], self.main_birth),
                                     (self.instance+'_collector', os.getpid(), self.self_birth)):
            point = process_point(self.native, pid, birth, interval)
            point.update(id=identity, instance=self.instance, overlap_tasks=len(self.tasks),
                         cold_owners=sum(s['label'] == 'report_cold_owner' for s in self.spans.values()))
            self.latest[identity.rsplit('_', 1)[-1]] = point
            if identity.endswith('_collector') and point.get('complete'):
                if max(point['rss'], point['footprint']) > 64*1024*1024:
                    self.mode = min(2, self.mode+1)
                    self.error('collector_memory_budget_degraded')
                if self.cpu_baseline is None:
                    self.cpu_baseline = (now, point['cpu_seconds'])
                elif now-self.cpu_baseline[0] >= 30:
                    cpu = (point['cpu_seconds']-self.cpu_baseline[1])/(now-self.cpu_baseline[0])*100
                    self.latest['collector_cpu_percent_one_core'] = cpu
                    self.cpu_baseline = (now, point['cpu_seconds'])
                    if cpu > 2:
                        self.mode = min(2,self.mode+1)
                        self.error('collector_cpu_budget_degraded')
            self.persist(self.store.append, point)
            if identity.endswith('_main') and not point['complete']:
                try:
                    birth_now = self.native.identity(pid)['start']
                    gone = birth_now != birth
                except OSError:
                    # ESRCH is absence; EACCES/EPERM is explicitly unknown.
                    import errno
                    gone = __import__('ctypes').get_errno() == errno.ESRCH
                if gone:
                    self.orphan = True
        self.sample_auxiliary(interval)
        self.last_main = now + interval

    def sample_host(self, now):
        host = dict(self.native.host(), id=self.instance+'_host', type='host',
                    instance=self.instance, mono=now, utc=time.time(), interval=self.configuration.host_interval_ms/1000)
        if not host['complete']:
            self.error('native_host_partial')
        self.latest['host'] = host
        self.persist(self.store.append, host)
        self.discover_auxiliary()
        self.last_host = now + self.configuration.host_interval_ms / 1000

    def discover_auxiliary(self):
        """A host-period provenance scan; known members use the active sample period."""
        if self.orphan:
            return
        try:
            identities = {}
            for pid in self.native.pids():
                try:
                    identities[pid] = self.native.identity(pid)
                except OSError:
                    pass
            proven = {self.parent['pid']:self.main_birth, **self.auxiliary}
            for _ in range(8):
                changed = False
                for pid, item in identities.items():
                    parent = identities.get(item['ppid'])
                    if (pid == os.getpid() or pid in proven or item['pgid'] == os.getpid()
                            or any(item['pgid'] == t['record']['pgid'] for t in self.tasks.values())):
                        continue
                    if (parent and proven.get(item['ppid']) == parent['start'] and item['start'] >= parent['start']
                            and len(self.auxiliary) < 256):
                        self.auxiliary[pid] = item['start']
                        proven[pid] = item['start']
                        changed = True
                if not changed:
                    break
        except OSError:
            self.error('auxiliary_discovery_failed')

    def sample_auxiliary(self, interval):
        members = []
        for pid, birth in list(self.auxiliary.items()):
            item = self.native.process(pid,birth)
            if not item.get('complete') and (item.get('errno') == 3 or item.get('reason') == 'pid_reused'):
                self.auxiliary.pop(pid,None)
                continue
            if item.get('complete') and any(item['pgid'] == t['record']['pgid'] for t in self.tasks.values()):
                self.auxiliary.pop(pid,None)
                continue
            members.append(item)
        live = [m for m in members if m['complete']]
        complete = len(live) == len(members)
        self.latest['auxiliary'] = dict(rss=sum(m['rss'] for m in live) if complete else None,
                                        footprint=sum(m['footprint'] for m in live) if complete else None,
                                        member_count=len(members),unreadable_count=len(members)-len(live),complete=complete)
        self.persist(self.store.append, dict(self.latest['auxiliary'],id=self.instance+'_auxiliary',
                     type='sample',instance=self.instance,utc=time.time(),mono=monotonic(),interval=interval))

    def health(self):
        record = dict(id=self.instance, kind='instance', instance=self.instance, started=self.started,
                      collection_started_at=self.started, preflight='not_collected', version=VERSION,
                      configuration=asdict(self.configuration), status='degraded' if self.errors or self.lost else 'recording',
                      updated=time.time(), collector_pid=os.getpid(), event_loss=self.lost, invalid_events=self.invalid,
                      errors=self.errors, orphan=self.orphan, mode=self.mode, written_bytes=self.store.written_bytes,
                      catalog_allocated_bytes=sum(p.stat().st_size for p in self.store.root.glob('metrics.sqlite3*') if p.is_file()),
                      evicted_bytes=self.store.evicted_bytes, latest=self.latest)
        self.persist(self.store.record, record)
        for task in self.tasks.values():
            task['record']['summary'] = merge_summaries(task['record'].get('prior_summary'), task['summary'].document())
            task['record']['observation_updated'] = time.time()
            task['record']['start_blind_seconds'] = max(0,task['first']-task['record']['started']) if task['first'] else None
            self.persist(self.store.record, task['record'])
        self.persist(self.store.flush)
        try:
            self.control.send(json.dumps({'health': record['status'], 'updated': record['updated']}).encode())
        except OSError:
            pass

    def run(self):
        while not self.stopping:
            for key, _ in self.selector.select(.01 if self.finalizations else .05):
                for _ in range(128):
                    try:
                        if key.data == 'local':
                            raw, address = key.fileobj.recvfrom(4097)
                        else:
                            raw = key.fileobj.recv(4097)
                        if len(raw) > 4096:
                            raise ValueError('event_too_large')
                        event = json.loads(raw)
                        if key.data == 'local':
                            if event.get('instance') != self.instance or event.get('kind') != 'diagnostic':
                                raise ValueError('invalid_diagnostic')
                            result = self.diagnostic(event['id'], event['seconds'], 'local_owner')
                            self.local.sendto(json.dumps({'diagnostic': result}).encode(), address)
                        else:
                            self.dispatch(event, key.data)
                    except BlockingIOError:
                        break
                    except (OSError, ValueError, KeyError, TypeError):
                        self.invalid += 1
                        if key.data == 'local':
                            try:
                                self.local.sendto(b'{"error":"diagnostic_rejected"}', address)
                            except (OSError, UnboundLocalError):
                                pass
            now = monotonic()
            self.finalize_batch()
            for identity, task in list(self.tasks.items()):
                if now >= task['due']:
                    self.sample_task(identity, task)
                    if self.orphan and task['tracker'].last_absent_confirmed:
                        self.finish(identity, 'unknown_parent_exit')
            if now >= self.last_main:
                self.sample_main(now)
            if now >= self.last_host:
                self.sample_host(now)
            if now >= self.last_heartbeat:
                self.health()
                self.last_heartbeat = now + 2
            if now >= self.last_quota:
                self.persist(self.store.enforce_quota)
                self.last_quota = now + 30
            if self.orphan and not self.tasks:
                self.stopping = True
        for identity in list(self.tasks):
            self.finish(identity, 'observation_stopped')
        for identity in list(self.spans):
            self.end_span(identity, time.time(), incomplete=True)
        deadline = monotonic()+3
        while self.finalizations and monotonic() < deadline:
            self.finalize_batch()
        for job in self.finalizations.values():
            job['record']['near_peak_scope'] = 'unavailable_interrupted_finalization'
            self.persist(self.store.record, job['record'])
        self.health()
        record = self.reader.record(self.instance)
        record.update(status='interrupted' if self.orphan or self.errors else 'complete', ended=time.time())
        self.persist(self.store.record, record)
        self.persist(self.store.close)
        self._local_directory.cleanup()


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--control-fd', type=int, required=True)
    parser.add_argument('--events-fd', type=int, required=True)
    args = parser.parse_args()
    control = socket.socket(fileno=args.control_fd)
    events = socket.socket(fileno=args.events_fd)
    control.settimeout(5)
    raw = control.recv(65537)
    if len(raw) > 65536:
        raise SystemExit('invalid collector snapshot')
    collector = Collector(json.loads(raw), control, events)
    def stop(_signal, _frame):
        collector.stopping = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    collector.run()


if __name__ == '__main__':
    main()
