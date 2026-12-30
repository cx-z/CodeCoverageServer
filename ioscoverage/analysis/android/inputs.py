"""Single current input-identity recipe for normal analysis and offline migration."""

from .structure import POLICY as HISTORY_POLICY
from .structure_storage import FORMAT as STRUCTURE_FORMAT
from ioscoverage.storage.android_independent_contract import FORMAT, TRIMMED_INTERMEDIATE_STORAGE
from ioscoverage.storage.android_fixed_contract import FORMAT as FIXED_FORMAT
from ioscoverage.storage.android_raw import OCCURRENCE_FORMAT


def independent_inputs(*, engine, cycle, manifest, manifest_sha256, runs, measurability):
    """Bind actual immutable inputs; formal-only fields are added by the caller."""
    return dict(engine=engine, build_id=manifest['build_id'], cycle_id=cycle['id'],
                manifest_sha256=manifest_sha256, git_sha=manifest['git_sha'],
                target_sha_at_build=manifest['target_sha_at_build'], merge_base_sha=manifest['merge_base_sha'],
                runs=runs, project=cycle['project'], variant=manifest['variant'],
                measurability=measurability, history_policy=HISTORY_POLICY, structure_storage=STRUCTURE_FORMAT,
                independent=True, independent_format=FORMAT, raw_storage=OCCURRENCE_FORMAT,
                intermediate_storage=TRIMMED_INTERMEDIATE_STORAGE, fixed_storage=FIXED_FORMAT,
                historical_evidence=[])
