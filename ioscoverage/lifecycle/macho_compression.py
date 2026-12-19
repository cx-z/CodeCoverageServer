"""Exact-Build offline filesystem maintenance, serialized with all runtime owners."""

import hashlib
import json
import sqlite3
import uuid
from contextlib import closing
from urllib.parse import quote

from ioscoverage.integrations.macho_compression import MachOCompression, MachOCompressionError
from ioscoverage.lifecycle.runtime_lock import RuntimeProcessLock
from ioscoverage.storage.common import ARTIFACT_STORAGE_NAMES


class MachOCompressionMaintenance:
    """Resolve one immutable iOS Build; never alter database or retirement duties."""

    def __init__(self, paths):
        self.paths = paths

    def run(self, cycle_id, build_id, *, apply=False, restore=False):
        """Dry-run or convert exactly one selected coverage binary while offline."""

        cycle_id, build_id = str(uuid.UUID(cycle_id)), str(uuid.UUID(build_id))
        paths = self.paths
        self._safe_path(paths.server_lock, missing=True)
        with RuntimeProcessLock(paths.server_lock) as lock:
            database = paths.database
            self._safe_path(database)
            uri = 'file:' + quote(str(database), safe='/') + '?mode=ro'
            with closing(sqlite3.connect(uri, uri=True)) as connection:
                connection.row_factory = sqlite3.Row
                connection.execute('PRAGMA query_only = ON')
                row = connection.execute(
                    'SELECT b.*, r.lifecycle FROM builds b JOIN cycle_rounds r '
                    'ON r.cycle_id=b.cycle_id AND r.round_number=b.round_number '
                    'WHERE b.id=? AND b.cycle_id=?', (build_id, cycle_id)).fetchone()
            if row is None or row['platform'] != 'ios' or row['coverage_engine'] != 'llvm':
                raise MachOCompressionError('compression_build_invalid', 'select an existing iOS/LLVM Build')
            if row['lifecycle'] != 'active' or row['artifact_state'] != 'ready':
                raise MachOCompressionError('compression_build_ineligible', 'only ready Builds in active rounds are eligible')
            role = row['coverage_binary']
            if role not in ('main_executable', 'debug_dylib'):
                raise MachOCompressionError('compression_build_invalid', 'unsupported coverage binary role')
            base = paths.data_dir / 'cycles' / cycle_id / 'builds' / build_id
            manifest_path = base / 'manifest.json'
            self._safe_path(manifest_path)
            if manifest_path.stat().st_size > 65536:
                raise MachOCompressionError('compression_manifest_invalid', 'Build manifest is too large')
            raw = manifest_path.read_bytes()
            expected = row['manifest_json'].encode('utf-8')
            if raw != expected + b'\n' or hashlib.sha256(expected).hexdigest() != row['manifest_sha256']:
                raise MachOCompressionError('compression_manifest_invalid', 'Build manifest differs from SQLite')
            manifest = json.loads(raw)
            descriptor = manifest['artifacts'][role]
            if manifest['coverage_binary'] != role or descriptor['size'] != row[role+'_size'] or descriptor['sha256'] != row[role+'_sha256']:
                raise MachOCompressionError('compression_manifest_invalid', 'coverage binary descriptor differs from SQLite')
            path = base / 'artifacts' / ARTIFACT_STORAGE_NAMES[role]
            self._safe_path(path)
            converter = MachOCompression((lock.lease_descriptor,))
            info = converter.verify(path, descriptor['size'], descriptor['sha256'])
            result = dict(cycle_id=cycle_id, build_id=build_id, coverage_binary=role,
                          dry_run=not apply, action='restore' if restore else 'compress',
                          logical_bytes=info.st_size, allocated_before=info.st_blocks*512,
                          compressed_before=bool(getattr(info, 'st_flags', 0) & 0x20))
            if not apply:
                return dict(result, status='dry_run', compressed=result['compressed_before'])
            workspace = paths.data_dir / '.staging'
            self._safe_path(workspace, missing=True)
            converted = converter.convert(path, descriptor['size'], descriptor['sha256'], workspace, restore=restore)
            return dict(result, **converted, compressed=bool(getattr(path.stat(), 'st_flags', 0) & 0x20))

    def _safe_path(self, path, missing=False):
        """Reject redirection anywhere below the runtime before opening managed data."""

        current = self.paths.root
        for part in path.relative_to(current).parts:
            current = current / part
            if current.is_symlink():
                raise MachOCompressionError('compression_path_invalid', 'managed paths must not contain symlinks')
            if not current.exists() and not missing:
                raise MachOCompressionError('compression_path_invalid', 'required managed file is missing')
