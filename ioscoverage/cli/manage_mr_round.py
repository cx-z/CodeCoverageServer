"""Offline operator repair of one exact finalizing round; never force archival."""

import argparse
import json
import threading

from ioscoverage.lifecycle.runtime_lock import RuntimeProcessLock
from ioscoverage.server.deployment import ServerDeploymentConfiguration
from ioscoverage.storage.cycle_rounds import CycleRoundMixin
from ioscoverage.storage.database import DatabaseMixin
from ioscoverage.storage.common import CoverageStoreError
from ioscoverage.storage.analysis_state import AnalysisStateStore


class _RoundAdministration(CycleRoundMixin,DatabaseMixin):
    def __init__(self,database_path):
        self.database_path=database_path
        self._mutation_lock=threading.RLock()

    @staticmethod
    def _utc_now():
        from datetime import datetime,timezone
        return datetime.now(timezone.utc).isoformat()


def main(arguments=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cycle_id')
    parser.add_argument('round_number',type=int)
    actions=parser.add_subparsers(dest='action',required=True)
    actions.add_parser('status')
    actions.add_parser('retry')
    repair=actions.add_parser('allow-pending-build')
    repair.add_argument('--build-id',required=True)
    repair.add_argument('--manifest-sha256',required=True)
    repair.add_argument('--actor',required=True)
    args=parser.parse_args(arguments)
    try:
        paths=ServerDeploymentConfiguration.load().runtime_paths
        with RuntimeProcessLock(paths.server_lock):
            owner=_RoundAdministration(paths.database)
            state=owner.get_round(args.cycle_id,args.round_number)
            if args.action!='status' and state['lifecycle']!='finalizing':
                raise CoverageStoreError('round_not_finalizing','Only a finalizing round can be repaired')
            if args.action=='allow-pending-build':
                owner.authorize_pending_build(args.cycle_id,args.round_number,args.build_id,args.manifest_sha256,args.actor)
            elif args.action=='retry':
                AnalysisStateStore(paths.database).for_task(state['task_id']).request_analysis(args.cycle_id,'manual_retry')
            print(json.dumps(owner.get_round(args.cycle_id,args.round_number),sort_keys=True))
        return 0
    except Exception as error:
        print(json.dumps(dict(error=getattr(error,'code','round_administration_failed'))))
        return 3


if __name__=='__main__':
    raise SystemExit(main())
