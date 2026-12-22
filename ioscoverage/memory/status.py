"""Presentation-only observation status; never proves business ownership or exit."""

import math
import time


def observation_state(record, instance, now=None):
    if record.get('ended') is not None:
        return 'complete'
    if record.get('status') == 'not_collected':
        return 'not_collected'
    if record.get('status') not in ('recording','degraded') or record.get('result'):
        return 'interrupted'
    updated = instance.get('updated')
    now = time.time() if now is None else now
    # Collector health normally updates every two seconds. Missing/stale/orphan
    # observation is unknown, not evidence that analysis is still executing.
    if (instance.get('status') in ('recording','degraded') and not instance.get('orphan')
            and record.get('owner') != 'orphan_unknown'
            and type(updated) in (int,float) and math.isfinite(updated)
            and 0 <= now-updated <= 30):
        return 'recording'
    return 'interrupted'


def observed_until(record):
    """Last recorded window boundary without inventing an execution end time."""
    return record.get('ended') if record.get('ended') is not None else (
        record.get('observation_updated') or record['started'])
