"""Durable reconciliation of MR line marks against observed fixed Git versions."""

from bisect import bisect_right
from collections import OrderedDict
from contextlib import contextmanager
from threading import Lock
from time import monotonic

from ioscoverage.analysis.mapping.mr_mark_identity import MRMarkIdentity
from ioscoverage.analysis.mr_presentation import LOCAL_ERRORS


RECOVERY_BATCH_SIZE = 2


class MRMarkObserver:
    """Computes Git transitions outside SQLite transactions and commits by revision."""

    def __init__(self, store, registry):
        self.store = store
        self.registry = registry
        self._retry_lock = Lock()
        self._web_retries = OrderedDict()
        self._cycle_locks = {}

    @contextmanager
    def ordered_intake(self, cycle_id, *, blocking=True):
        """Orders MR verification and durable intake for one Cycle across Web and sync."""

        with self._retry_lock:
            lock, users = self._cycle_locks.get(cycle_id, (None, 0))
            if lock is None:
                lock = Lock()
            self._cycle_locks[cycle_id] = lock, users + 1
        acquired = lock.acquire(blocking=blocking)
        try:
            yield acquired
        finally:
            if acquired:
                lock.release()
            with self._retry_lock:
                _, users = self._cycle_locks[cycle_id]
                if users == 1:
                    del self._cycle_locks[cycle_id]
                else:
                    self._cycle_locks[cycle_id] = lock, users - 1

    def observe(self, cycle_id, version, diff):
        """Records a verified version inside its ordered intake section."""

        return self.store.observe(cycle_id, version, diff["head_sha"])

    def refresh(self, cycle_id, project, newer):
        """Retries local proof outside the intake section, throttled on hot polls."""

        now = monotonic()
        with self._retry_lock:
            if not newer and self._web_retries.get(cycle_id, 0) > now:
                return
            self._web_retries[cycle_id] = now + 15
            self._web_retries.move_to_end(cycle_id)
            while len(self._web_retries) > 64:
                self._web_retries.popitem(last=False)
        self.reconcile(cycle_id, project)

    def reconcile(self, cycle_id, project, cancelled=lambda: False, *, deadline=None):
        """Retries pending transitions in observation order for each active mark."""

        snapshot = self.store.snapshot(cycle_id)
        if not snapshot or not snapshot[2]:
            return
        state, marks, observations, submissions = snapshot
        try:
            identity = MRMarkIdentity(self.registry.repository(project))
        except LOCAL_ERRORS:
            return "repository_unavailable"
        transitions = []
        blocked_reason = None
        versions = [row["version"] for row in observations]
        for mark in marks:
            location = mark["path"], mark["line"]
            previous_head = mark["head_sha"]
            transition = None
            if deadline is not None and monotonic() >= deadline:
                break
            start = bisect_right(versions, mark["version"])
            for version, head_sha in observations[start:start + RECOVERY_BATCH_SIZE]:
                if cancelled():
                    return
                if deadline is not None and monotonic() >= deadline:
                    break
                try:
                    confirmed, location = identity.follow(previous_head, head_sha, *location)
                except LOCAL_ERRORS:
                    blocked_reason = "line_proof_unavailable"
                    break
                if not confirmed:
                    blocked_reason = "line_identity_ambiguous"
                    break
                if location is None:
                    status = "invalidated"
                elif (version, *location) in submissions:
                    # An explicit later mark (even if revoked) wins over a
                    # previously hidden mark that only now resolves here.
                    status = "superseded"
                else:
                    status = "active"
                transition = mark["id"], version, head_sha, location, status
                if status != "active":
                    break
                previous_head = head_sha
            if transition:
                transitions.append(transition)
        if transitions and not cancelled():
            self.store.advance(cycle_id, state["revision"], transitions)
        return blocked_reason
