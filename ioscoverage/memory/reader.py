"""Read-only catalog, streaming samples, and peak-preserving bounded display buckets."""

import json
from bisect import bisect_right
import math
import os
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from .files import private_directory, safe_file

ID_PATTERN = re.compile(r'^[a-zA-Z0-9_-]{1,96}$')


class MonitorReader:
    def __init__(self, root):
        self.root = Path(root)

    @contextmanager
    def database(self):
        private_directory(self.root)
        path = self.root / 'metrics.sqlite3'
        fd = safe_file(path, os.O_RDONLY)
        os.close(fd)
        for suffix in ('-wal', '-shm', '-journal'):
            sibling = path.with_name(path.name + suffix)
            if sibling.exists() or sibling.is_symlink():
                fd = safe_file(sibling, os.O_RDONLY)
                os.close(fd)
        db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=.1)
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA cache_size=-512')
        try:
            yield db
        finally:
            db.close()

    def list_records(self, kind='task', *, instance=None, project=None, platform=None,
                     result=None, since=0, until=1e12, offset=0, limit=100):
        if not 1 <= limit <= 100 or not 0 <= offset <= 100000:
            raise ValueError('invalid_page')
        query = 'SELECT payload FROM records WHERE kind=? AND started>=? AND started<=?'
        args = [kind, since, until]
        if kind == 'activity':
            query = 'SELECT payload FROM records WHERE kind=? AND started<=? AND (ended IS NULL OR ended>=?)'
            args = [kind, until, since]
        for column, value in (('instance', instance), ('project', project), ('platform', platform), ('result', result)):
            if value is not None:
                query += ' AND ' + column + '=?'
                args.append(value)
        query += ' ORDER BY peak DESC,started DESC LIMIT ? OFFSET ?'
        with self.database() as db:
            return [json.loads(row[0]) for row in db.execute(query, args + [limit, offset])]

    def record(self, identity):
        if not ID_PATTERN.fullmatch(identity):
            raise ValueError('invalid_monitoring_id')
        with self.database() as db:
            row = db.execute('SELECT payload FROM records WHERE id=?', (identity,)).fetchone()
            return json.loads(row[0]) if row else None

    def range(self, instance):
        with self.database() as db:
            row = db.execute('SELECT MIN(started),MAX(ended),SUM(size) FROM segments WHERE instance=?', (instance,)).fetchone()
        return {'earliest_available': row[0], 'latest_available': row[1], 'retained_bytes': row[2] or 0}

    def points(self, instance, identity=None, since=0, until=1e12, max_rows=1_000_000):
        if not ID_PATTERN.fullmatch(instance) or not 1 <= max_rows <= 1_000_000:
            raise ValueError('invalid_sample_range')
        with self.database() as db:
            rows = db.execute('SELECT name,size FROM segments WHERE instance=? AND ended>=? AND started<=? ORDER BY started',
                              (instance, since, until)).fetchall()
        count = 0
        for name, watermark in rows:
            parts = Path(name).parts
            if len(parts) != 2 or parts[0] != instance or not re.fullmatch('[0-9a-f]{32}\\.jsonl', parts[1]):
                raise ValueError('invalid_segment_path')
            private_directory(self.root / 'samples')
            private_directory(self.root / 'samples' / instance)
            try:
                fd = safe_file(self.root / 'samples' / name, os.O_RDONLY)
            except FileNotFoundError:
                yield {'type': 'gap', 'reason': 'quota_eviction_during_read', 'utc': since}
                continue
            os.close(fd)
            for line in self._segment_lines(self.root / 'samples' / name,watermark,since):
                if isinstance(line,dict):
                    yield line
                    break
                try:
                    point = json.loads(line,parse_constant=lambda value: (_ for _ in ()).throw(ValueError('nonfinite')))
                    if not isinstance(point,dict) or point.get('type') not in ('sample','host'):
                        raise ValueError('invalid_sample')
                    for key in ('utc','mono'):
                        if type(point.get(key)) not in (int,float) or not math.isfinite(point[key]):
                            raise ValueError('invalid_sample_clock')
                    if point['type']=='sample':
                        if type(point.get('complete')) is not bool or type(point.get('interval')) not in (int,float) or not 0 < point['interval'] < 1e6:
                            raise ValueError('invalid_sample_quality')
                        for metric in ('rss','footprint'):
                            value=point.get(metric)
                            if value is not None and (type(value) not in (int,float) or not math.isfinite(value) or value < 0):
                                raise ValueError('invalid_sample_metric')
                except (ValueError, UnicodeError):
                    yield {'type': 'gap', 'reason': 'invalid_segment_line', 'utc': since}
                    break
                if not since <= point['utc'] <= until:
                    continue
                if identity is not None and point.get('id') != identity:
                    continue
                count += 1
                if count > max_rows:
                    yield {'type': 'gap', 'reason': 'row_limit', 'utc': point['utc']}
                    return
                yield point

    @staticmethod
    def _segment_lines(path, watermark, since):
        """Read bounded blocks; no descriptor survives a yield to a slow reader."""
        consumed,pending = 0,b''
        while consumed < watermark:
            try:
                fd = safe_file(path,os.O_RDONLY)
                with os.fdopen(fd,'rb') as stream:
                    stream.seek(consumed)
                    chunk = stream.read(min(64 << 10,watermark-consumed))
            except FileNotFoundError:
                yield {'type':'gap','reason':'quota_eviction_during_read','utc':since}
                return
            if not chunk:
                yield {'type':'gap','reason':'truncated_segment','utc':since}
                return
            consumed += len(chunk)
            lines = (pending+chunk).split(b'\n')
            pending = lines.pop()
            for line in lines:
                if len(line)+1 > 65536:
                    yield {'type':'gap','reason':'truncated_segment','utc':since}
                    return
                yield line+b'\n'
            if len(pending) >= 65536:
                yield {'type':'gap','reason':'truncated_segment','utc':since}
                return
        if pending:
            yield {'type':'gap','reason':'truncated_segment','utc':since}

    def curve(self, instance, identity, since, until, limit=2000):
        metrics = ("wired_bytes", "compressor_bytes", "swap_used_bytes") if identity.endswith("_host") else ("rss", "footprint")
        result = self._display_curve(self.points(instance, identity, since, until), metrics, since, until, limit)
        result['range'] = self.range(instance)
        return result

    def combined_curve(self, owners, since, until, limit=2000, overlaps=()):
        """One scan per instance; preserve execution boundaries and unknown overlaps."""
        starts = [pair[0] for pair in overlaps]

        def samples():
            scanned = 0
            for instance, identities in owners.items():
                for point in self.points(instance, None, since, until, max_rows=1_000_000-scanned):
                    if point.get('type') == 'gap':
                        yield point
                        continue
                    scanned += 1
                    if point.get('id') in identities:
                        index = bisect_right(starts, point['utc'])-1
                        if index >= 0 and point['utc'] < overlaps[index][1]:
                            point = dict(point, complete=False, rss=None, footprint=None,
                                         reasons=['overlapping_executions_without_synchronized_total'])
                        yield point
                    if scanned >= 1_000_000:
                        yield {'type':'gap','utc':point['utc'],'reason':'row_limit'}
                        return
        return self._display_curve(samples(), ('rss','footprint'), since, until, limit)

    @staticmethod
    def _display_curve(source, metrics, since, until, limit):
        if not 10 <= limit <= 2000 or not 0 < until - since <= 31 * 86400:
            raise ValueError('invalid_curve_range')
        # Min/max of each metric plus an invalid point, with bounded bucket state.
        bucket_count = limit // (len(metrics)*2+1)
        buckets = {}
        gaps = []
        previous = None
        run = 0
        source_points = 0
        for point in source:
            if point.get('type') == 'gap':
                run += 1
                previous = None
                if len(gaps) < 20:
                    gaps.append(point)
                continue
            source_points += 1
            point = dict(point)
            if point.get('type') == 'host':
                vm = point.get('vm')
                page = point.get('page_size', 1)
                point.update(wired_bytes=vm['wire_count']*page if vm else None,
                             compressor_bytes=vm['compressor_page_count']*page if vm else None,
                             swap_used_bytes=point['swap']['used'] if point.get('swap') else None,
                             complete=bool(vm), interval=point.get('interval',5))
            if (not point.get('complete') or previous is None or not previous.get('complete')
                    or (point.get('instance'), point['id']) != (previous.get('instance'), previous['id'])
                    or not 0 < point['mono']-previous['mono'] <= 2*previous['interval']
                    or abs((point['utc']-previous['utc'])-(point['mono']-previous['mono'])) > max(1, previous['interval'])):
                run += 1
            point['display_run'] = run
            previous = point
            bucket = min(bucket_count - 1, int((point['utc'] - since) / (until - since) * bucket_count))
            slots = buckets.setdefault(bucket, {})
            if not point.get('complete'):
                slots['gap'] = point
            else:
                for metric in metrics:
                    value = point.get(metric)
                    if value is None:
                        continue
                    for mode, compare in (('min', min), ('max', max)):
                        key = metric + mode
                        extreme = slots.get(key)
                        if extreme is None or compare(extreme[metric], value) == value:
                            slots[key] = point
        points = {(p.get('instance'), p['mono'], p['id']): p for b in buckets.values() for p in b.values()}
        # Members are private detail at peaks; avoid multiplying process inventories in UI.
        compact = [{k: v for k, v in p.items() if k != 'members'} for p in sorted(points.values(), key=lambda p: (p['utc'],p['mono']))]
        return {'points': compact, 'gaps': gaps, 'buckets': 'min/max of RSS and footprint; invalid buckets retained',
                'metrics': metrics, 'source_points': source_points}

    def stages(self, identity, offset=0, limit=100):
        if not ID_PATTERN.fullmatch(identity) or not 1 <= limit <= 100 or not 0 <= offset <= 100000:
            raise ValueError('invalid_stage_page')
        with self.database() as db:
            rows = db.execute("SELECT payload FROM records WHERE kind='stage' AND payload LIKE ? ORDER BY started LIMIT ? OFFSET ?",
                              ('%"task":"' + identity + '"%', limit, offset))
            return [json.loads(r[0]) for r in rows]
