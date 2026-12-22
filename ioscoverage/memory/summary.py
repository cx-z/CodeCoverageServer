"""Bounded online statistics; durations never bridge invalid or delayed samples."""


class Summary:
    def __init__(self, warning, limit):
        self.thresholds = {'warning': warning, 'limit': limit}
        self.previous = None
        self.points = 0
        self.valid_points = 0
        self.valid_seconds = 0.0
        self.unknown_seconds = 0.0
        self.max_interval_seconds = 0.0
        self.metrics = {m: {'peak_bytes': None, 'peak_at': None, 'peak_members': [], 'weighted_sum': 0.0,
                            'warning': self._duration(), 'limit': self._duration()}
                        for m in ('rss', 'footprint')}
        self.runs = {(m, k): 0.0 for m in self.metrics for k in self.thresholds}

    @staticmethod
    def _duration():
        return {'total_seconds': 0.0, 'longest_seconds': 0.0}

    def add(self, point):
        self.points += 1
        valid = point.get('complete', False)
        if valid:
            self.valid_points += 1
            for name, values in self.metrics.items():
                value = point.get(name)
                if value is not None and (values['peak_bytes'] is None or value > values['peak_bytes']):
                    values.update(peak_bytes=value, peak_at=point['utc'],
                                  peak_members=point.get('members', [])[:64])
        previous, self.previous = self.previous, point
        if previous is None:
            return
        dt = point['mono'] - previous['mono']
        self.max_interval_seconds = max(self.max_interval_seconds, dt)
        wall_dt = point['utc'] - previous['utc']
        usable = (valid and previous.get('complete', False) and 0 < dt <= 2 * previous['interval']
                  and abs(wall_dt - dt) <= max(1, previous['interval']))
        if not usable:
            self.unknown_seconds += max(dt, wall_dt, 0)
            for key in self.runs:
                self.runs[key] = 0.0
            return
        self.valid_seconds += dt
        for name, values in self.metrics.items():
            values['weighted_sum'] += previous[name] * dt
            for label, threshold in self.thresholds.items():
                key = (name, label)
                if previous[name] > threshold:
                    self.runs[key] += dt
                    values[label]['total_seconds'] += dt
                    values[label]['longest_seconds'] = max(values[label]['longest_seconds'], self.runs[key])
                else:
                    self.runs[key] = 0.0

    def document(self):
        result = {'points': self.points, 'valid_points': self.valid_points, 'valid_seconds': self.valid_seconds,
                  'unknown_seconds': self.unknown_seconds, 'max_interval_seconds': self.max_interval_seconds}
        for name, values in self.metrics.items():
            result[name] = {k: v for k, v in values.items() if k != 'weighted_sum'}
            result[name]['mean_bytes'] = values['weighted_sum'] / self.valid_seconds if self.valid_seconds else None
        return result


def near_peak(points, peaks):
    """Second streaming pass after final peaks are known; only retained intervals qualify."""
    summaries = {m: Summary(0, 1) for m in peaks}
    # Reuse the exact same validity/duration rule, using the final 90% threshold.
    for name, summary in summaries.items():
        summary.thresholds = {'warning': peaks[name] * .9 if peaks[name] is not None else float('inf'), 'limit': float('inf')}
    for point in points:
        for summary in summaries.values():
            summary.add(point)
    return {name: summaries[name].document()[name]['warning'] for name in peaks}


def merge_summaries(before, after):
    """Combine observed segments without bridging a collector restart gap."""
    if not before:
        return after
    result = {key: before.get(key, 0) + after.get(key, 0)
              for key in ('points', 'valid_points', 'valid_seconds', 'unknown_seconds')}
    result['max_interval_seconds'] = max(before.get('max_interval_seconds', 0), after.get('max_interval_seconds', 0))
    for metric in ('rss', 'footprint'):
        a,b = before[metric],after[metric]
        peak = a if (a.get('peak_bytes') or 0) > (b.get('peak_bytes') or 0) else b
        value = {key:peak.get(key) for key in ('peak_bytes', 'peak_at', 'peak_members')}
        for label in ('warning', 'limit'):
            value[label] = {'total_seconds':a[label]['total_seconds']+b[label]['total_seconds'],
                            'longest_seconds':max(a[label]['longest_seconds'],b[label]['longest_seconds'])}
        duration = result['valid_seconds']
        value['mean_bytes'] = ((a.get('mean_bytes') or 0)*before.get('valid_seconds',0) +
                               (b.get('mean_bytes') or 0)*after.get('valid_seconds',0))/duration if duration else None
        result[metric]=value
    return result


def add_clipped_interval(summary, previous, current, start, end):
    """Split a valid left-held interval at explicit stage boundaries."""
    if previous is None:
        return
    left = max(previous['mono'], start)
    right = min(current['mono'], end)
    if right <= left:
        return
    dt = current['mono'] - previous['mono']
    wall = current['utc'] - previous['utc']
    valid = (previous.get('complete') and current.get('complete') and
             0 < dt <= 2*previous['interval'] and abs(wall-dt) <= max(1,previous['interval']))
    summary.previous = None
    a = dict(previous, mono=left, utc=previous['utc']+left-previous['mono'], complete=bool(valid))
    b = dict(current if right == current['mono'] else previous,
             mono=right, utc=previous['utc']+right-previous['mono'], complete=bool(valid))
    summary.add(a)
    summary.add(b)
