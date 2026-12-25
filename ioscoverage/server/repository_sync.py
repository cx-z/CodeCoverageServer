"""Server-owned periodic and on-demand synchronization of registered MR repositories."""

import logging
import threading
import time
from collections import OrderedDict
from concurrent.futures import Future, TimeoutError

from ioscoverage.integrations.gitlab_mr import GitLabMRClientError
from ioscoverage.integrations.git_sync import GitRepositorySynchronizer, RepositorySyncError
from ioscoverage.server.logging import write_log
from ioscoverage.server.mr_mark_observer import RECOVERY_BATCH_SIZE


DEFAULT_REPOSITORY_SYNC_INTERVAL_SECONDS = 60.0
MARK_RECOVERY_PROOF_SECONDS = 2.0
REPOSITORY_SHUTDOWN_SECONDS = 20.0


class RepositorySyncService:
    """Serializes all Git mutations on one worker; the condition protects its queue."""

    def __init__(self, coverage_store, gitlab_client, logger,
                 interval_seconds=DEFAULT_REPOSITORY_SYNC_INTERVAL_SECONDS,
                 runtime_lock_descriptor=None, mark_observer=None):
        """Captures trusted collaborators without modifying Cycle or analysis state."""

        if interval_seconds <= 0:
            raise ValueError("repository synchronization interval must be positive")
        self.coverage_store = coverage_store
        self.gitlab_client = gitlab_client
        self.logger = logger
        self.mark_observer = mark_observer
        self.finalizer = None
        self.interval_seconds = interval_seconds
        self._condition = threading.Condition()
        self._cancellation = threading.Event()
        self._requests = {}
        self._queue = OrderedDict()
        self._worker = None
        # Only the sync worker advances recovery rounds. Observations remain durable.
        self._mark_recovery_progress = {}
        self._synchronizer = GitRepositorySynchronizer(
            coverage_store.project_registry, self._cancellation, runtime_lock_descriptor)

    def start(self):
        """Starts an immediate sweep and a periodic timer without blocking HTTP startup."""

        with self._condition:
            if self._worker is not None:
                return
            self._worker = threading.Thread(target=self._run, name="ios-coverage-repository-sync", daemon=False)
            self._worker.start()

    def request_cycle(self, cycle_id, required_shas=()):
        """Coalesces identical queued/running requests; Build repair receives queue priority."""

        key = (cycle_id, tuple(sorted(set(required_shas))))
        with self._condition:
            if self._cancellation.is_set():
                raise RepositorySyncError("repository_sync_stopping", "repository synchronization is stopping")
            future = self._requests.get(key)
            if future is None:
                future = Future()
                self._requests[key] = future
                self._queue[key] = future
            if required_shas and key in self._queue:
                self._queue.move_to_end(key, last=False)
            self._condition.notify_all()
            return future

    def ensure_cycle(self, cycle_id, required_shas):
        """Waits a bounded time for one missing-object repair outside storage locks."""

        with self.coverage_store.reader_gate.suspend_for_repository_repair():
            future = self.request_cycle(cycle_id, required_shas)
            try:
                future.result(timeout=120.0)
            except TimeoutError:
                raise RepositorySyncError("repository_sync_timeout", "repository synchronization is still pending; retry the request") from None

    def shutdown(self):
        """Cancels Git commands, joins the owner, and refuses to release a live group."""

        with self._condition:
            self._cancellation.set()
            self._condition.notify_all()
            worker = self._worker
        if worker is not None:
            worker.join(timeout=REPOSITORY_SHUTDOWN_SECONDS)
            critical=getattr(self.finalizer,'critical_work',None)
            if worker.is_alive() and critical is not None and critical.is_set():
                # Cancellation only applies to barrier waits. Do not release the
                # service lease while its own thread still publishes or deletes.
                worker.join()
        if ((worker is not None and worker.is_alive())
                or self._synchronizer.has_active_process_group()):
            raise RepositorySyncError("repository_sync_termination_failed", "repository synchronization could not be stopped safely")

    def _run(self):
        """Processes requests serially and refreshes both branch tips on every sweep."""

        deadline = 0.0
        sweep_pending = set()
        try:
            while not self._cancellation.is_set():
                if deadline is not None and time.monotonic() >= deadline:
                    sweep_pending = self._enqueue_registered_cycles()
                    deadline = None
                # Only this sweep's finite work controls cooldown. Later explicit
                # requests may keep the queue busy without postponing discovery.
                if deadline is None and not sweep_pending:
                    deadline = time.monotonic() + self.interval_seconds
                with self._condition:
                    if self._cancellation.is_set():
                        break
                    if not self._queue:
                        self._condition.wait(max(0.0, deadline - time.monotonic()))
                        continue
                    key, future = self._queue.popitem(last=False)
                    if not future.set_running_or_notify_cancel():
                        self._requests.pop(key, None)
                        sweep_pending.discard(future)
                        continue
                error = None
                try:
                    self._synchronize_cycle(*key)
                except Exception as caught:
                    code = getattr(caught, "code", "repository_sync_failed")
                    error = caught if isinstance(caught, RepositorySyncError) else RepositorySyncError(
                        code, "registered MR repository could not be synchronized")
                    if code not in ("mr_not_open", "repository_sync_stopping"):
                        write_log(self.logger, "repository_sync_failed", level=logging.WARNING,
                                  cycle_id=key[0], reason=code)
                with self._condition:
                    self._requests.pop(key, None)
                if error is None:
                    future.set_result(None)
                else:
                    future.set_exception(error)
                sweep_pending.discard(future)
        finally:
            with self._condition:
                pending = list(self._requests.values())
                self._requests.clear()
                self._queue.clear()
            for future in pending:
                if not future.done():
                    future.set_exception(RepositorySyncError(
                        "repository_sync_stopping", "repository synchronization is stopping"))

    def _enqueue_registered_cycles(self):
        """Returns this sweep's coalesced Futures; later requests do not extend its lifetime."""

        pending = set()
        try:
            cycles = self.coverage_store.list_repository_sync_cycles()
            for cycle in cycles:
                if self._cancellation.is_set():
                    break
                if cycle.get("mr_iid") and cycle.get("mr_url"):
                    pending.add(self.request_cycle(str(cycle["id"])))
        except Exception as error:
            write_log(self.logger, "repository_sync_scan_failed", level=logging.WARNING,
                      reason=getattr(error, "code", "repository_sync_failed"))
        return pending

    def _synchronize_cycle(self, cycle_id, required_shas):
        """Re-queries registry-bounded MR identity and synchronizes without advancing head."""

        cycle = self.coverage_store.get_cycle(cycle_id)
        if self.finalizer is not None:
            attempted_retirements = set()
            # Archive keepers and cutoff ownership are durable. Resume retirement
            # even when GitLab is unavailable, before observing the current round.
            if not required_shas:
                self._retire_archived_rounds(cycle_id, attempted_retirements)
            merge_request = self.gitlab_client.fetch(cycle['mr_url'],allow_closed=True)
            if merge_request.project != cycle['project'] or str(merge_request.iid)!=str(cycle['mr_iid']):
                raise RepositorySyncError('repository_sync_mr_mismatch','MR does not match its Cycle')
            if merge_request.state in ('closed','merged'):
                # Intake closes as soon as termination is observed, even if version lookup fails.
                diff={key:getattr(merge_request,key) for key in ('base_sha','start_sha','head_sha')}
                if self.coverage_store.get_round(cycle_id)['lifecycle']=='active':
                    self.coverage_store.observe_mr_lifecycle(cycle_id,dict(state=merge_request.state,diff=diff))
            version=self.gitlab_client.fetch_latest_version(cycle['mr_url'])
            observation=self.finalizer.observation(merge_request,version)
            self.coverage_store.observe_mr_lifecycle(cycle_id,observation)
            if merge_request.state in ('closed','merged'):
                if required_shas:
                    # Exact repair must work even before pending-input finalization can run,
                    # and after the source branch has disappeared.
                    self._synchronizer.synchronize(merge_request,required_shas=required_shas,fixed_only=True)
                for owner in self.coverage_store.list_rounds(cycle_id):
                    if owner['lifecycle']=='finalizing':
                        self.finalizer.finalize(cycle_id,owner['round_number'],cancellation_event=self._cancellation)
                if not required_shas:
                    self._retire_archived_rounds(cycle_id, attempted_retirements)
                return
            # Previously closed blocked rounds keep their own cutoff and task after reopening.
            for owner in self.coverage_store.list_rounds(cycle_id):
                if owner['lifecycle']=='finalizing':
                    self.finalizer.finalize(cycle_id,owner['round_number'],cancellation_event=self._cancellation)
            if not required_shas:
                self._retire_archived_rounds(cycle_id, attempted_retirements)
            cycle = self.coverage_store.get_cycle(cycle_id)
        if required_shas or self.mark_observer is None:
            merge_request = self._fetch_cycle_mr(cycle)
            self._synchronizer.synchronize(merge_request, required_shas)
        else:
            merge_request = self._synchronize_with_marks(cycle)
        write_log(self.logger, "repository_synchronized", cycle_id=cycle_id,
                  project=merge_request.project)

    def _retire_archived_rounds(self,cycle_id,attempted=None):
        """Attempt each round once per pass, including newly published archives."""
        if attempted is None:
            attempted = set()
        for owner in self.coverage_store.list_rounds(cycle_id):
            if self._cancellation.is_set():
                return
            if owner['lifecycle']=='archived' and owner['round_number'] not in attempted:
                # Failed attempts retry on the next pass, without another immediate drain.
                attempted.add(owner['round_number'])
                try:
                    # Durable completion skips maintenance, including after restart.
                    if self.coverage_store.retirement_status(owner) == 'complete':
                        continue
                    self.finalizer.retire(cycle_id,owner['round_number'],cancellation_event=self._cancellation)
                except Exception as error:
                    write_log(self.logger,'mr_retirement_failed',level=logging.WARNING,
                        cycle_id=cycle_id,round_number=owner['round_number'],reason=getattr(error,'code','mr_retirement_failed'))

    def _fetch_cycle_mr(self, cycle):
        """Confirms the fetched MR still matches its registered Cycle."""

        merge_request = self.gitlab_client.fetch(cycle.get("mr_url"))
        if (merge_request.project != cycle["project"]
                or str(merge_request.iid) != str(cycle.get("mr_iid"))):
            raise RepositorySyncError("repository_sync_mr_mismatch", "MR does not match the registered Cycle")
        return merge_request

    def _synchronize_with_marks(self, cycle):
        """Retains a bounded batch of historical heads and retries ordered line proof."""

        cycle_id = cycle["id"]
        observer = self.mark_observer
        with observer.ordered_intake(cycle_id, blocking=False) as acquired:
            if acquired:
                merge_request = self._fetch_cycle_mr(cycle)
                if not self._cancellation.is_set() and observer.store.tracks_marks(cycle_id):
                    self._observe_line_marks(cycle, merge_request)
        if not acquired:
            # The Web request owns observation intake. Keep the sync queue moving.
            merge_request = self._fetch_cycle_mr(cycle)
        current = {merge_request.base_sha, merge_request.start_sha, merge_request.head_sha}
        through, batch = self._mark_recovery_batch(cycle_id, current)
        observed_shas = tuple(item["head_sha"] for item in batch)
        failed = ()
        try:
            failed = self._synchronizer.synchronize(merge_request, observed_shas=observed_shas)
            if batch:
                # Optional failures are retried on the next round so later heads get a turn.
                self._mark_recovery_progress[cycle_id] = (batch[-1]["first_version"], through)
            else:
                self._mark_recovery_progress.pop(cycle_id, None)
        finally:
            reason = observer.reconcile(
                cycle_id, merge_request.project, self._cancellation.is_set,
                deadline=time.monotonic() + MARK_RECOVERY_PROOF_SECONDS)
            if not self._cancellation.is_set() and (failed or reason):
                write_log(self.logger, "mr_mark_recovery_pending", level=logging.WARNING,
                          cycle_id=cycle_id, failed_fetches=len(failed or ()),
                          fetch_reason=failed[0] if failed else None, proof_reason=reason)
        return merge_request

    def _mark_recovery_batch(self, cycle_id, current):
        """Walks a fixed observation range, then revisits outstanding heads."""

        store = self.mark_observer.store
        after, through = self._mark_recovery_progress.get(cycle_id, ("", None))
        limit = RECOVERY_BATCH_SIZE + len(current)
        through, pending = store.pending_heads(cycle_id, limit, after=after, through=through)
        batch = tuple(item for item in pending if item["head_sha"] not in current)[:RECOVERY_BATCH_SIZE]
        if not batch and after:
            through, pending = store.pending_heads(cycle_id, limit)
            batch = tuple(item for item in pending if item["head_sha"] not in current)[:RECOVERY_BATCH_SIZE]
        return through, batch

    def _observe_line_marks(self, cycle, merge_request):
        """Records the verified diff ID before Git fetch can fail or the live MR advances."""

        try:
            version = self.gitlab_client.fetch_latest_version(cycle["mr_url"])
        except GitLabMRClientError as error:
            write_log(self.logger, "mr_mark_observation_pending", level=logging.WARNING,
                      cycle_id=cycle["id"], reason=error.code)
            return
        diff = {name: getattr(merge_request, name) for name in ("base_sha", "start_sha", "head_sha")}
        if version["diff"] == diff:
            self.mark_observer.observe(cycle["id"], version["id"], diff)
