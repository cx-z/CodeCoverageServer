"""Read-only process attribution by registered group and native birth identity."""

import time
from .clock import monotonic


class GroupSampler:
    def __init__(self, native, pgid, leader_start=None):
        self.native = native
        self.pgid = pgid
        self.leader_start = leader_start
        self.known = {}
        self.empty_seen = False
        self.last_absent_confirmed = False

    def sample(self, interval, *, detailed=True):
        began = monotonic()
        reasons = []
        enumeration_ok = True
        self.last_absent_confirmed = False
        members = []
        try:
            pids = self.native.pids(2, self.pgid)  # PROC_PGRP_ONLY, not command-name matching
        except OSError:
            pids = set()
            reasons.append('enumeration_failed')
            enumeration_ok = False
        if len(pids) > 256:
            reasons.append('member_limit')
        if self.empty_seen and pids:
            reasons.append('group_identity_after_empty_unknown')
        if not pids:
            if enumeration_ok:
                self.empty_seen = True
            reasons.append('group_not_observed')
        for pid in sorted(pids)[:256]:
            item = self.native.process(pid, self.known.get(pid))
            if item.get('complete'):
                if pid == self.pgid and self.leader_start is not None and item['start'] != self.leader_start:
                    item.update(complete=False, reason='leader_pid_reused')
                elif self.leader_start is not None and item['start'] < self.leader_start:
                    item.update(complete=False, reason='member_predates_group')
                else:
                    if len(self.known) < 1024:
                        self.known[pid] = item['start']
                    else:
                        reasons.append('identity_history_limit')
            members.append(item)
        # Previously discovered members that leave the group remain visible and
        # make the total incomplete; disappearance is not business exit proof.
        for pid, birth in list(self.known.items()):
            if pid in pids:
                continue
            item = self.native.process(pid, birth)
            if not item.get('complete') and item.get('errno') not in (3,) and item.get('reason') != 'pid_reused':
                reasons.append('known_descendant_unreadable')
            if item.get('complete') and item['pgid'] != self.pgid:
                reasons.append('escaped_descendant')
                members.append(dict(item, escaped=True))
        try:
            after = self.native.pids(2, self.pgid)
            self.last_absent_confirmed = enumeration_ok and not pids and not after and not any(m.get('escaped') for m in members) and 'known_descendant_unreadable' not in reasons
            if pids != after:
                reasons.append('membership_changed_during_scan')
        except OSError:
            reasons.append('enumeration_recheck_failed')
        missing = sum(not m['complete'] for m in members)
        if missing:
            reasons.append('unreadable_members')
        complete = not reasons and bool(members)
        totals = {metric: sum(m[metric] for m in members if m.get('complete')) for metric in ('rss', 'footprint')}
        return dict(type='sample', mono=began, utc=time.time(), interval=interval,
                    scan_seconds=monotonic() - began, complete=complete,
                    rss=totals['rss'] if complete else None, footprint=totals['footprint'] if complete else None,
                    partial=totals, missing_members=missing, member_count=len(pids), reasons=sorted(set(reasons)),
                    members=members[:64] if detailed else [], detail_truncated=len(members) > 64 or not detailed)


def process_point(native, pid, birth, interval):
    began = monotonic()
    item = native.process(pid, birth)
    return dict(item, type='sample', mono=began, utc=time.time(), interval=interval,
                scan_seconds=monotonic()-began)
