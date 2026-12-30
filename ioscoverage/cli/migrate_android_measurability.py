"""Explicit offline classification migration; never schedules Gradle on the server."""

import argparse
import json
from pathlib import Path

from ioscoverage.operations.android_measurability_migration import Migration
from ioscoverage.server.deployment import ServerDeploymentConfiguration


def main(arguments=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',type=Path)
    parser.add_argument('--work',type=Path,required=True)
    parser.add_argument('--model',type=Path,action='append',default=[])
    parser.add_argument('phase',choices=('plan','apply','verify'))
    args=parser.parse_args(arguments)
    try:
        deployment=ServerDeploymentConfiguration.load(args.config) if args.config else ServerDeploymentConfiguration.load()
        operation=Migration(deployment,args.work)
        result=operation.plan(args.model) if args.phase=='plan' else getattr(operation,args.phase)()
    except Exception as error:
        # Raw exceptions may contain local repository paths. Detailed artifacts
        # remain private; the public operational status is bounded and safe.
        print(json.dumps(dict(status='failed',error=type(error).__name__)))
        return 3
    print(json.dumps(dict(status=result.get('status','planned'),phase=args.phase,
        contexts=len(result.get('objects',result.get('contexts',{}))) if not isinstance(result.get('contexts'),int) else result['contexts'],
        unproven=result.get('unproven',sum(o['unproven'] for o in result.get('objects',[]))))))
    return 0
