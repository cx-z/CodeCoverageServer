"""Explicit offline compression/restore CLI for one immutable iOS Build."""

import argparse
import json
import sqlite3
from pathlib import Path

from ioscoverage.integrations.macho_compression import MachOCompressionError
from ioscoverage.lifecycle.macho_compression import MachOCompressionMaintenance
from ioscoverage.lifecycle.runtime_lock import RuntimeLockError
from ioscoverage.server.deployment import ServerDeploymentConfiguration


def main(arguments=None):
    """Default to inspection; apply requires exclusive ownership of configured runtime."""

    parser = argparse.ArgumentParser(description='Compress or restore one iOS coverage Mach-O offline (dry-run by default).')
    parser.add_argument('--config', type=Path, help='deployment JSON (default: config/server.json)')
    parser.add_argument('--cycle-id', required=True)
    parser.add_argument('--build-id', required=True)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--restore', action='store_true', help='restore ordinary uncompressed representation')
    args = parser.parse_args(arguments)
    try:
        deployment = (ServerDeploymentConfiguration.load(args.config) if args.config is not None
                      else ServerDeploymentConfiguration.load())
        paths = deployment.runtime_paths
        result = MachOCompressionMaintenance(paths).run(args.cycle_id, args.build_id,
                                                       apply=args.apply, restore=args.restore)
    except (MachOCompressionError, RuntimeLockError, ValueError, OSError, sqlite3.Error) as error:
        print(json.dumps(dict(status='failed', error=getattr(error, 'code', 'compression_maintenance_failed'),
                              message=str(error), dry_run=not args.apply), sort_keys=True))
        return 3
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
