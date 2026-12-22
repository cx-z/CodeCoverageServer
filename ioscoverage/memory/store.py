"""Collector-confined sample writer and independent, quota-limited SQLite catalog."""

import json
import fcntl
import os
import re
import sqlite3
import time
from .clock import monotonic
import uuid

from .files import private_directory, safe_file

SEGMENT_BYTES = 8 << 20
MAX_LINE_BYTES = 64 << 10


class MonitorStore:
    def __init__(self, root, instance, configuration):
        self.writer_fd = None
        try:
            self._open(root, instance, configuration)
        except BaseException:
            if getattr(self, 'db', None) is not None:
                self.db.close()
            if self.writer_fd is not None:
                os.close(self.writer_fd)
                self.writer_fd = None
            raise

    def _open(self, root, instance, configuration):
        if not isinstance(instance,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,96}',instance):
            raise ValueError('invalid_monitoring_instance')
        self.root = private_directory(root, create=True)
        self.samples = private_directory(self.root / 'samples', create=True)
        self.directory = private_directory(self.samples / instance, create=True)
        self.instance = instance
        self.configuration = configuration
        self.writer_fd = safe_file(self.root / (instance+'.writer.lock'), os.O_CREAT | os.O_RDWR)
        try:
            fcntl.flock(self.writer_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(self.writer_fd)
            self.writer_fd = None
            raise OSError('monitoring_writer_already_active')
        self.path = self.root / 'metrics.sqlite3'
        for suffix in ('', '-wal', '-shm', '-journal'):
            p = self.path.with_name(self.path.name + suffix)
            if p.exists() or p.is_symlink():
                fd = safe_file(p, os.O_RDONLY)
                os.close(fd)
        fd = safe_file(self.path, os.O_CREAT | os.O_RDWR)
        os.close(fd)
        self.db = sqlite3.connect(str(self.path), timeout=.05)
        self.db.execute('PRAGMA journal_mode=DELETE')
        self.db.execute('PRAGMA auto_vacuum=INCREMENTAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('PRAGMA cache_size=-512')
        self.db.execute('PRAGMA max_page_count={}'.format((configuration.catalog_quota_bytes - (512 << 10)) // 2 // 4096))
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS records (
            id TEXT PRIMARY KEY, instance TEXT, kind TEXT, started REAL, ended REAL,
            peak REAL, project TEXT, platform TEXT, result TEXT, payload TEXT);
          CREATE INDEX IF NOT EXISTS record_order ON records(kind, peak DESC);
          CREATE INDEX IF NOT EXISTS record_time ON records(instance, started);
          CREATE INDEX IF NOT EXISTS record_scan ON records(kind, started, id);
          CREATE TABLE IF NOT EXISTS segments (
            name TEXT PRIMARY KEY, instance TEXT, started REAL, ended REAL, size INTEGER, closed INTEGER);
        ''')
        self.file = None
        self.segment = None
        self.segment_start = 0
        self.segment_size = 0
        self.pending = 0
        self.written_bytes = 0
        self.evicted_bytes = 0
        self.last_flush = monotonic()
        self.reconcile()

    def reconcile(self):
        # An old unflushed tail is not published by the watermark. Keep its valid
        # durable prefix, mark the old observation interrupted; never repair business data.
        rows = self.db.execute("SELECT id,payload FROM records WHERE instance=? AND payload LIKE '%\"status\":\"recording\"%' LIMIT 160", (self.instance,)).fetchall()
        for identity, payload in rows:
            value = json.loads(payload)
            if value.get('status') == 'recording':
                value['status'] = 'interrupted'
                value['restart_gap'] = True
                data = json.dumps(value, separators=(',', ':'))
                self.db.execute('UPDATE records SET payload=? WHERE id=?', (data, identity))
        self.db.execute('UPDATE segments SET closed=1 WHERE instance=?', (self.instance,))
        self.db.commit()

    def record(self, value):
        data = json.dumps(value, separators=(',', ':'), allow_nan=False)
        if len(data.encode()) > MAX_LINE_BYTES:
            raise ValueError('monitoring_record_too_large')
        size = self.path.stat().st_size
        if size >= self.configuration.catalog_quota_bytes // 2 - (512 << 10):
            self.db.execute('DELETE FROM records WHERE id IN (SELECT id FROM records WHERE ended IS NOT NULL ORDER BY started LIMIT 250)')
        self.db.execute('INSERT OR REPLACE INTO records VALUES(?,?,?,?,?,?,?,?,?,?)', (
            value['id'], self.instance, value['kind'], value.get('started', time.time()), value.get('ended'),
            (value.get('summary') or {}).get('footprint', {}).get('peak_bytes'), value.get('project'),
            value.get('platform'), value.get('result'), data))

    def append(self, value):
        encoded = (json.dumps(value, separators=(',', ':'), allow_nan=False) + '\n').encode()
        if len(encoded) > MAX_LINE_BYTES:
            raise ValueError('monitoring_sample_too_large')
        if self.file is not None and (self.segment_size + len(encoded) > SEGMENT_BYTES or monotonic() - self.segment_opened_mono >= 900):
            self.close_segment()
        if self.file is None:
            try:
                self.enforce_quota(reserve=SEGMENT_BYTES, commit=False)
                self.segment = self.instance + '/' + uuid.uuid4().hex + '.jsonl'
                fd = safe_file(self.samples / self.segment, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                self.file = os.fdopen(fd, 'wb', buffering=64 << 10)
                self.segment_start = value['utc']
                self.segment_opened_mono = monotonic()
                self.segment_size = 0
                self.db.execute('INSERT INTO segments VALUES(?,?,?,?,?,0)',
                                (self.segment, self.instance, self.segment_start, value['utc'], 0))
                self.db.commit()  # Publish the open segment's reservation before accepting another writer.
            except BaseException:
                self.db.rollback()
                if self.file is not None:
                    self.file.close()
                    self.file = None
                raise
        self.file.write(encoded)
        self.segment_size += len(encoded)
        self.pending += len(encoded)
        self.written_bytes += len(encoded)
        self.segment_end = value['utc']
        if self.pending >= 256 << 10:
            self.flush()

    def flush(self):
        if self.file is not None:
            self.file.flush()
            os.fsync(self.file.fileno())
            self.db.execute('UPDATE segments SET ended=?,size=? WHERE name=?',
                            (self.segment_end, self.segment_size, self.segment))
        self.db.commit()  # sample fsync precedes persisted catalog watermark
        self.pending = 0
        self.last_flush = monotonic()

    def close_segment(self):
        if self.file is not None:
            self.flush()
            self.file.close()
            self.file = None
            self.db.execute('UPDATE segments SET closed=1 WHERE name=?', (self.segment,))
            self.db.commit()

    def enforce_quota(self, reserve=0, commit=True):
        now = time.time()
        if not self.db.in_transaction:
            self.db.execute('BEGIN IMMEDIATE')
        rows = self.db.execute('SELECT name,ended,size,closed,instance FROM segments ORDER BY started').fetchall()
        normalized = []
        for name, ended, size, closed, owner in rows:
            if not isinstance(owner,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,96}',owner) or not re.fullmatch(re.escape(owner)+r'/[0-9a-f]{32}\.jsonl',name):
                raise ValueError('invalid_monitoring_segment_identity')
            if not closed and owner != self.instance:
                descriptor = safe_file(self.root / (owner+'.writer.lock'), os.O_CREAT | os.O_RDWR)
                try:
                    try:
                        fcntl.flock(descriptor,fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        pass  # A live monitoring writer retains its current segment FD.
                    else:
                        closed = 1
                        self.db.execute('UPDATE segments SET closed=1 WHERE name=?',(name,))
                finally:
                    os.close(descriptor)
            normalized.append((name,ended,size,closed))
        rows = normalized
        # Include actual files, including crash tails not reflected by a watermark.
        actual = {}
        for directory in self.samples.iterdir():
            private_directory(directory)
            for path in directory.iterdir():
                fd = safe_file(path, os.O_RDONLY)
                actual[str(path.relative_to(self.samples))] = os.fstat(fd).st_size
                os.close(fd)
        total = sum(actual.values()) + sum(max(0,SEGMENT_BYTES-actual.get(name,0))
                       for name, _, _, closed in rows if not closed)
        known = {r[0] for r in rows}
        for name in actual.keys() - known:
            # Unindexed crash remnants are monitoring-owned; only remove old files.
            path = self.samples / name
            if path.stat().st_mtime < now - self.configuration.samples_retention_hours * 3600:
                path.unlink()
                total -= actual[name]
        for name, ended, size, closed in rows:
            if not closed or (name == self.segment and self.file is not None):
                continue
            if total + reserve <= self.configuration.samples_quota_bytes and ended >= now - self.configuration.samples_retention_hours * 3600:
                continue
            path = self.samples / name
            if path.exists():
                fd = safe_file(path, os.O_RDONLY)
                os.close(fd)
                path.unlink()
            released = actual.get(name, 0)
            total -= released
            self.evicted_bytes += released
            self.db.execute('DELETE FROM segments WHERE name=?', (name,))
        if total + reserve > self.configuration.samples_quota_bytes:
            raise OSError('samples_quota_exhausted')
        cutoff = now - self.configuration.summary_retention_days * 86400
        self.db.execute('DELETE FROM records WHERE ended < ?', (cutoff,))
        # Reserve room for rollback journal, finishing records and SQLite pages.
        catalog_size = sum(p.stat().st_size for p in self.root.glob('metrics.sqlite3*') if p.is_file())
        count = self.db.execute('SELECT COUNT(*) FROM records').fetchone()[0]
        if catalog_size >= self.configuration.catalog_quota_bytes // 2 - (512 << 10) or count > 20000:
            self.db.execute('DELETE FROM records WHERE id IN (SELECT id FROM records WHERE ended IS NOT NULL ORDER BY started LIMIT 1000)')
        if commit:
            self.db.commit()
            self.db.execute('PRAGMA incremental_vacuum(256)')

    def close(self):
        try:
            self.close_segment()
            self.db.commit()
        finally:
            if self.file is not None:
                try:
                    self.file.close()
                except OSError:
                    pass
                self.file = None
            self.db.close()
            if self.writer_fd is not None:
                os.close(self.writer_fd)
                self.writer_fd = None
