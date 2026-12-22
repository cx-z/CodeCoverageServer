"""Request-confined, read-only Cycle projection over retained execution records."""

import json
import math
import time

from .config import MemoryMonitoringConfiguration
from .reader import ID_PATTERN
from .summary import merge_summaries
from .status import observation_state, observed_until


class CycleMemoryView:
    """Group before pagination; never rewrite collector records or business state."""

    def __init__(self, reader):
        self.reader = reader
        self.configurations = {}
        self.instances = {}
        self.now = time.time()

    @staticmethod
    def _where(filters):
        clauses = ["kind='task'", "json_type(payload,'$.cycle')='text'"]
        args = []
        for column in ('project','platform','result','instance'):
            if filters.get(column) is not None:
                clauses.append(column+'=?');args.append(filters[column])
        for key, operator in (('since','>='),('until','<=')):
            if filters.get(key) is not None:
                value = float(filters[key])
                if not math.isfinite(value):
                    raise ValueError('invalid_cycle_time')
                clauses.append('started'+operator+'?');args.append(value)
        return ' AND '.join(clauses),args

    def _records(self, identities, filters):
        # The writer creates record_scan(kind,started,id), including on reopen.
        # Chronological keyset batches stream each matching record once, and
        # close the transaction before consumers touch files or HTTP output.
        where,args = self._where(filters)
        where += " AND json_extract(payload,'$.cycle') IN ("+','.join('?' for _ in identities)+')'
        args += list(identities)
        cursor = None
        while True:
            after = ' AND (started,id)>(?,?)' if cursor is not None else ''
            with self.reader.database() as db:
                rows = db.execute('SELECT started,id,payload FROM records WHERE '+where+after+
                                  ' ORDER BY started,id LIMIT 100',args+(list(cursor) if cursor else [])).fetchall()
            if not rows:
                return
            for started,identity,payload in rows:
                yield json.loads(payload)
            cursor = rows[-1][:2]

    def _instance(self, identity):
        if identity not in self.instances:
            record = self.reader.record(identity) or {}
            self.instances[identity] = {key:record[key] for key in
                                       ('configuration','status','updated','orphan') if key in record}
        return self.instances[identity]

    def _attempts(self, cycle, filters, offset):
        where,args = self._where(filters)
        with self.reader.database() as db:
            rows = db.execute("SELECT payload FROM records WHERE "+where+
                              " AND json_extract(payload,'$.cycle')=? ORDER BY started DESC,id DESC LIMIT 100 OFFSET ?",
                              args+[cycle,offset]).fetchall()
        attempts = []
        for row in rows:
            record = json.loads(row[0])
            value = {key:record.get(key) for key in ('id','started','ended','round','generation','result','status')}
            value['observation_state'] = observation_state(record,self._instance(record['instance']),self.now)
            attempts.append(value)
        return attempts

    def _thresholds(self, instance):
        if instance not in self.configurations:
            defaults = MemoryMonitoringConfiguration()
            config = self._instance(instance).get('configuration',{})
            self.configurations[instance] = (config.get('warning_bytes',defaults.warning_bytes),
                                             config.get('limit_bytes',defaults.limit_bytes))
        return self.configurations[instance]

    def _summarize(self, records, collect_owners=False):
        groups = {}
        for record in records:
            cycle = record['cycle']
            state = groups.get(cycle)
            if state is None:
                state = dict(summary=None,latest=None,quality=set(),thresholds=set(),rounds=set(),
                             started=record['started'],until=record['started'],analysis_seconds=0,
                             overlaps=[],count=0,active=0,unknown=0,end_unknown=False)
                if collect_owners:
                    state['owners'] = {}
                groups[cycle] = state
            summary = record.get('summary')
            if summary:
                state['summary'] = merge_summaries(state['summary'],summary)
            state['quality'].add(record.get('status','not_collected'))
            state['thresholds'].add(self._thresholds(record['instance']))
            if record.get('round') is not None:
                state['rounds'].add(record['round'])
            left,right = record['started'],observed_until(record)
            if left < state['until']:
                overlap = (left,min(right,state['until']))
                if overlap[1] > overlap[0]:
                    if state['overlaps'] and overlap[0] <= state['overlaps'][-1][1]:
                        state['overlaps'][-1] = (state['overlaps'][-1][0],max(state['overlaps'][-1][1],overlap[1]))
                    else:
                        state['overlaps'].append(overlap)
            state['analysis_seconds'] += max(0,right-max(left,state['until']))
            state['until'] = max(state['until'],right)
            state['count'] += 1
            observed = observation_state(record,self._instance(record['instance']),self.now)
            if record.get('ended') is None:
                state['end_unknown'] = True
                state['active' if observed == 'recording' else 'unknown'] += 1
            # Input is chronological: only the latest projection is retained.
            state['latest'] = {key:record.get(key) for key in ('id','started','project','platform','result','facts')}
            state['latest_state'] = observed
            if collect_owners:
                state['owners'].setdefault(record['instance'],set()).add(record['id'])
        result = {}
        for cycle,state in groups.items():
            summary,overlaps = state['summary'],state['overlaps']
            mixed = len(state['thresholds']) != 1
            if summary:
                for metric in ('rss','footprint'):
                    summary[metric] = dict(summary[metric])
                    summary[metric].pop('peak_members',None)
                    if overlaps:
                        summary[metric].update(peak_bytes=None,peak_at=None,mean_bytes=None)
                    if mixed or overlaps:
                        for label in ('warning','limit'):
                            summary[metric][label] = dict(total_seconds=None,longest_seconds=None)
                if overlaps:
                    summary['valid_seconds'] = None
            latest = state['latest']
            quality = ('degraded' if state['unknown'] or overlaps or mixed or state['quality']-{'complete','recording'}
                       else 'recording' if state['active'] else 'complete')
            warning,limit = next(iter(state['thresholds']))
            value = dict(id=cycle,project=latest.get('project'),platform=latest.get('platform'),
                         result=latest.get('result'),facts=latest.get('facts'),
                         started=state['started'],ended=None if state['end_unknown'] else state['until'],
                         observed_until=state['until'],attempt_count=state['count'],
                         active_attempts=state['active'],unknown_attempts=state['unknown'],
                         observation_state='recording' if state['active'] else state['latest_state'],
                         round_count=len(state['rounds']),status=quality,summary=summary,
                         analysis_seconds=state['analysis_seconds'],
                         thresholds=None if mixed else dict(warning_bytes=warning,limit_bytes=limit),
                         mixed_thresholds=mixed,overlaps=overlaps)
            if collect_owners:
                value['owners'] = state['owners']
            result[cycle] = value
        return result

    def list(self, *, offset=0, limit=100, **filters):
        if not 0 <= offset <= 100000 or not 1 <= limit <= 100:
            raise ValueError('invalid_cycle_page')
        where,args = self._where(filters)
        group = "SELECT json_extract(payload,'$.cycle') AS cycle,MAX(peak) AS peak,MAX(started) AS latest FROM records WHERE "+where+' GROUP BY cycle'
        with self.reader.database() as db:
            total = db.execute('SELECT COUNT(*) FROM ('+group+')',args).fetchone()[0]
            identities = [r[0] for r in db.execute(group+' ORDER BY peak DESC,latest DESC,cycle LIMIT ? OFFSET ?',args+[limit,offset])]
        states = self._summarize(self._records(identities,filters)) if identities else {}
        cycles = []
        for identity in identities:
            if identity in states:
                cycles.append(states[identity])
        return dict(cycles=cycles,total=total,offset=offset,limit=limit)

    def detail(self, cycle, *, attempt_offset=0, limit=2000, **filters):
        if not ID_PATTERN.fullmatch(cycle) or not 0 <= attempt_offset <= 100000 or not 10 <= limit <= 2000:
            raise ValueError('invalid_cycle_memory_query')
        value = self._summarize(self._records([cycle],filters),collect_owners=True).get(cycle)
        if value is None:
            raise ValueError('cycle_not_collected')
        owners = value.pop('owners')
        value['attempts'] = self._attempts(cycle,filters,attempt_offset)
        value['attempt_offset'] = attempt_offset
        # A display request has a bounded horizon. Historical summaries are not
        # recalculated from retained/downsampled samples when older files expire.
        end = max(value['observed_until'],value['started']+.001)
        start = max(value['started'],end-31*86400)
        value['curve'] = self.reader.combined_curve(owners,start,end,limit,value['overlaps'])
        value['curve_window'] = dict(since=start,until=end)
        value['raw_points_missing'] = max(0,(value.get('summary') or {}).get('points',0)-value['curve']['source_points'])
        valid_seconds = (value.get('summary') or {}).get('valid_seconds')
        value['unobserved_seconds'] = max(0,end-value['started']-valid_seconds) if valid_seconds is not None else None
        value['scope'] = 'Retained analysis process groups for this Cycle; shared main/host memory is separate. Execution gaps are not zero-filled.'
        return value
