"""Read-only memory exports and explicit, expiring local-owner diagnostics."""

import argparse
import json
import os
import socket
import sqlite3
import stat
import sys
import tempfile
from pathlib import Path

from ioscoverage.server.deployment import ServerDeploymentConfiguration
from ioscoverage.memory.reader import MonitorReader
from ioscoverage.memory.export import detail, export
from ioscoverage.memory.files import private_directory, read_json


def diagnostic(root, identity, seconds, instance=None):
    if not 1 <= seconds <= 900:
        raise ValueError('diagnostic duration must be 1..900 seconds')
    private_directory(root)
    active = read_json(root / 'active.json')
    if instance is not None and active['instance'] != instance:
        raise ValueError('selected_instance_is_not_active')
    path = Path(active['socket'])
    private_directory(path.parent)
    info = path.lstat()
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
        raise ValueError('unsafe_diagnostic_socket')
    with tempfile.TemporaryDirectory(prefix='cov-memory-client-', dir=str(Path('/tmp').resolve())) as directory:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.bind(directory + '/reply')
            sock.settimeout(2)
            sock.sendto(json.dumps({'kind': 'diagnostic', 'instance': active['instance'],
                                   'id': identity, 'seconds': seconds}).encode(), str(path))
            response = json.loads(sock.recv(4096))
            if 'error' in response:
                raise ValueError(response['error'])
            return response


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path)
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('status')
    listing = sub.add_parser('list')
    listing.add_argument('--offset', type=int, default=0)
    listing.add_argument('--limit', type=int, default=100)
    listing.add_argument('--instance')
    task = sub.add_parser('detail')
    task.add_argument('--task', required=True)
    task.add_argument('--stage-offset', type=int, default=0)
    exporting = sub.add_parser('export')
    exporting.add_argument('--task', required=True)
    exporting.add_argument('--format', choices=['json', 'csv', 'html'], default='json')
    exporting.add_argument('--since', type=float)
    exporting.add_argument('--until', type=float)
    exporting.add_argument('--max-rows', type=int, default=1_000_000)
    diagnosing = sub.add_parser('diagnose')
    diagnosing.add_argument('--task', required=True)
    diagnosing.add_argument('--seconds', type=int, default=60)
    diagnosing.add_argument('--instance')
    args = parser.parse_args(arguments)
    try:
        deployment = ServerDeploymentConfiguration.load(args.config) if args.config else ServerDeploymentConfiguration.load()
        root = deployment.runtime_paths.logs_dir / 'memory'
        reader = MonitorReader(root)
        if args.command == 'status':
            try:
                values = reader.list_records('instance')
            except FileNotFoundError:
                values = []
            print(json.dumps({'configured_enabled': deployment.memory_monitoring.enabled,
                              'collection': 'not_collected' if not values else 'see_instances', 'instances': values}))
        elif args.command == 'list':
            print(json.dumps(reader.list_records(instance=args.instance, offset=args.offset, limit=args.limit)))
        elif args.command == 'detail':
            print(json.dumps(detail(reader, args.task, stage_offset=args.stage_offset)))
        elif args.command == 'export':
            export(reader, args.task, args.format, sys.stdout, since=args.since, until=args.until, max_rows=args.max_rows)
        else:
            print(json.dumps(diagnostic(root, args.task, args.seconds, args.instance)))
        return 0
    except (OSError, ValueError, sqlite3.Error) as error:
        # No fallback, path/credential printing, dependency preparation or mutable open.
        print(json.dumps({'error': 'memory_monitor_unavailable', 'reason': str(error) if isinstance(error, ValueError) else 'not_collected_or_storage_unavailable'}), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
