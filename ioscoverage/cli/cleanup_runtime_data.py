"""CLI for dependency-driven runtime cleanup; dry-run is the default."""

import argparse
import json
import os
import tempfile
from pathlib import Path
from typing import Optional, Sequence

from ioscoverage.lifecycle.cleanup import RuntimeCleanupError, RuntimeDataCleaner
from ioscoverage.server.deployment import (
    ServerDeploymentConfiguration,
    ServerDeploymentConfigurationError,
)


def _write_plan(path, plan):
    """Publish a complete fsynced private audit file atomically, without replacing one."""
    from ioscoverage.analysis.android.publication import sync
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w',encoding='utf-8',dir=path.parent,
                prefix='.android-cleanup-plan-',delete=False) as output:
            temporary = Path(output.name)
            json.dump(plan,output,sort_keys=True)
            output.flush()
            os.fsync(output.fileno())
        os.link(temporary,path,follow_symlinks=False)
        sync(path.parent)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def build_parser() -> argparse.ArgumentParser:
    """Keep runtime configured; Android apply additionally requires an exact audit plan."""

    parser = argparse.ArgumentParser(
        description="Safely compact configured iOS Coverage Server runtime data (dry-run by default)."
    )
    parser.add_argument("--config", type=Path, help="deployment JSON (default: config/server.json)")
    parser.add_argument(
        "--apply", action="store_true",
        help="apply the verified deletion plan; the coverage server must be stopped",
    )
    parser.add_argument('--android-independent',action='store_true',
        help='audit only redundant Android independent results; apply is offline only')
    parser.add_argument('--mr-round',nargs=2,metavar=('CYCLE_ID','ROUND'),help='offline final MR retirement for one exact archived round')
    parser.add_argument('--plan',type=Path,
        help='Android exact plan: create exclusively on dry-run, read and revalidate on apply')
    return parser


def main(arguments: Optional[Sequence[str]] = None) -> int:
    """Loads the server runtime configuration and emits one JSON summary."""

    parsed = build_parser().parse_args(arguments)
    try:
        deployment = (ServerDeploymentConfiguration.load(parsed.config) if parsed.config is not None
                      else ServerDeploymentConfiguration.load())
        paths = deployment.runtime_paths
        if parsed.mr_round:
            from ioscoverage.lifecycle.mr_retirement import MRRoundRetirement
            if parsed.android_independent or (parsed.apply and parsed.plan is None):
                raise RuntimeCleanupError('reviewed_plan_required','Use --mr-round CYCLE ROUND --plan FILE; do not combine cleaner modes')
            expected=json.loads(parsed.plan.read_bytes()) if parsed.apply else None
            result=MRRoundRetirement(paths).run(parsed.mr_round[0],int(parsed.mr_round[1]),apply=parsed.apply,expected_plan=expected)
            if parsed.plan is not None and not parsed.apply:
                if parsed.plan.resolve().is_relative_to(paths.root):
                    raise RuntimeCleanupError('plan_path_invalid','Store the exact plan outside runtime_root')
                _write_plan(parsed.plan,result)
        elif parsed.android_independent:
            from ioscoverage.lifecycle.android_independent_cleanup import AndroidIndependentCleaner
            if parsed.apply and parsed.plan is None:
                raise RuntimeCleanupError('reviewed_plan_required','Use --plan with a reviewed Android dry-run')
            expected = json.loads(parsed.plan.read_bytes()) if parsed.apply else None
            result = AndroidIndependentCleaner(paths).run(apply=parsed.apply,expected_plan=expected)
            if parsed.plan is not None and not parsed.apply:
                # Audit files belong outside managed runtime, never beside results.
                if parsed.plan.resolve().is_relative_to(paths.root):
                    raise RuntimeCleanupError('plan_path_invalid','Store the audit plan outside runtime_root')
                _write_plan(parsed.plan,result)
        else:
            if parsed.plan is not None:
                raise RuntimeCleanupError('plan_scope_invalid','--plan requires --android-independent')
            result = RuntimeDataCleaner(paths).run(apply=parsed.apply)
    except (ServerDeploymentConfigurationError, RuntimeCleanupError, OSError, ValueError) as error:
        print(json.dumps({
            "status": "failed", "error": getattr(error, "code", "configuration_error"),
            "message": getattr(error, "message", str(error)), "dry_run": not parsed.apply,
        }, sort_keys=True))
        return 3
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
