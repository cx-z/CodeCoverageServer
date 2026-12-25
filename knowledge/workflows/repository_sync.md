# Registered MR repository synchronization

1. **Entry:** automatic service startup and a periodic sweep 60 seconds after the previous sweep's discovered work finishes; Cycle creation/reuse queues an immediate request. A slow sweep never immediately schedules another full maintenance pass. Only persisted Cycles with an MR are discovered. Production lifecycle observation also accepts closed/merged MRs for finalization; fixed-only retention does not require their source branch. Archived rounds remain discoverable for reopening. No browser request is required.
2. **Call chain:** `ProbeHTTPServer` lifecycle -> `server/repository_sync.py` (`RepositorySyncService`) -> CoverageStore Cycle reads -> registry-bounded GitLab MR GET -> `integrations/git_sync.py` (`GitRepositorySynchronizer`). The returned project/IID must match the Cycle. Every sweep fetches both branch tips, even if MR head/diff refs are unchanged, so target-only pushes are not missed.
3. **Repository selection:** Cycle.project -> startup-fixed ProjectRegistry repository. `origin` must identify the same registered GitLab host and project using HTTPS, SSH URL, or SCP-style SSH. The server uses existing noninteractive Git read credentials, never its GitLab API token. Both source and target branches must exist in that origin; unregistered/fork remotes are not guessed.
4. **Writes:** explicit source/target refspecs populate only `refs/ioscoverage/branches/<branch-name-hash>`. Exact MR base/start/head and requested Build SHAs are checked as commit objects and retained under `refs/ioscoverage/commits/<sha>`. Missing exact objects get a bounded SHA fetch; unavailable objects fail safely. `--refmap=` suppresses configured remote-tracking side updates. HEAD, worktree, index, local branches, ordinary remote refs and FETCH_HEAD are unchanged. No tags, pruning, submodule recursion or automatic maintenance runs.
5. **Build registration repair:** the route first uses the unchanged storage validation. Only `git_object_not_found` queues a priority repair and waits up to 120 seconds, outside the store mutation guard. The same manifest and untouched streams are retried once. All immutable Git/merge-base/artifact checks still apply. Sync failure returns a safe HTTP 503 and publishes no Build. Other validation failures never cause fetch.
6. **Concurrency/lifecycle:** one worker serializes Git writes. A condition protects the queue and coalesces identical queued/running requests; network, Git and SQLite work run outside it. Startup/polling failures are isolated per request and retried on a later sweep. Every Git command has a 30-second deadline and owns a cancellable process group; shutdown cancels/joins the worker before service ownership is released. Unproven child termination prevents successful close and further Git commands. GitLab GET retains its existing 10-second timeout. Git output/remote URLs/credentials never enter responses or logs.
7. **Identity boundary:** synchronization supplies fixed Git objects and records annotation observations. Cycle head/base, Build/Run inputs, analysis generation and formal results retain their existing owners. Existing transient MR presentation caches recover under their normal bounded retry.

The serial worker tracks the finite set of coalesced Futures returned by each
discovery pass. Completion, failure or dequeue of a cancelled Future releases
that pass's obligation; later explicit requests do not extend it. The cooldown
starts when those obligations finish even if ordinary explicit traffic keeps
the shared queue nonempty. Empty/failed discovery also waits a full interval.
Queue coalescing, FIFO ordinary requests, priority Build repair and shutdown
cancellation retain their existing condition-protected ownership.

For a Cycle tracked by the Web mark feature, Cycle reads and periodic sync serialize live ref verification through durable observation intake per Cycle. The periodic worker skips its observation lookup when a Web request owns intake and continues ordinary Git synchronization. It retains at most two extra historical heads per pass through the same private commit refs. The worker advances its per-Cycle position after each batch of attempts, including failed optional fetches. Each pass through the backlog ends at the observation watermark captured at its start, then selection starts again at the oldest outstanding head. A service restart starts selection from the durable backlog. Required Build repair runs on its existing path without annotation lookup, fetch, or proof. Recovery keeps every pending observation and processes each active mark in version order with a bounded batch and time budget between Git proofs. The Web reader also retries local proof at a bounded interval, including for closed MRs. Missing source or ambiguous identity leaves the affected cursor pending. A later explicit mark supersedes an older unresolved mark once reconciliation proves both refer to the same line. A confirmed modification or deletion durably ends the mark. The SQLite revision guards progress against concurrent intake and writes. A pending historical fetch or blocked proof produces a single `mr_mark_recovery_pending` warning per worker pass with stable reason codes.

Discovery uses `CoverageStore.list_repository_sync_cycles`, a minimal persisted-identity read without registry-dependent display projection. Each queued Cycle then passes the usual registered-project validation individually. Historical Cycles from removed projects fail only their own requests and do not prevent healthy startup/periodic synchronization; ordinary list/detail behavior is unchanged.

The Git command environment preserves `core.sshCommand`, `GIT_SSH_COMMAND` and `GIT_SSH` selection and arguments. New process sessions with DEVNULL stdin provide no controlling terminal; Git terminal prompting and credential-manager interaction are disabled, Git/SSH askpass are set to the failing `/usr/bin/false` helper, and `SSH_ASKPASS_REQUIRE=never` disables SSH askpass requests. Existing noninteractive credential helpers remain available. The command deadline and process-group cancellation still bound a slow transport.

Build repair passes lowercase snapshot identities, matching storage validation, while retaining the exact original manifest and its hash. Uppercase/mixed-case input remains accepted under the existing contract.

Tests: `tests/integrations/test_git_sync.py`, `tests/server/test_repository_sync.py`, and the real-artifact missing-object HTTP regression in `tests/server/test_api_contracts.py`.

Discovery returns the finite set of Futures owned by that sweep. A fixture that
disables periodic discovery must return an empty set, preserving both cooldown
and the exclusive on-demand repair path; a truthy placeholder does not satisfy
this internal contract.

## Lifecycle observations

Production's registered-repository worker also opts into closed/merged lookup,
commits an input cutoff immediately upon observing termination, then verifies the
latest version. `GitRepositorySynchronizer.synchronize(fixed_only=True)` retains
only exact registered commits when closed source branches no longer exist. The
worker invokes the bounded `MRFinalizer` under the existing runtime/scheduler
owners. Before finalization, ended-MR repair requests still fetch their exact
`required_shas` through the registered fixed-only path, even while pending inputs
block archival and the source branch is gone. Repository cancellation reaches both
scheduler-idle and storage mutation-guard waits, allowing repository shutdown to
join before analysis shutdown. Reopened MRs create a new round; previously blocked cutoff rounds keep
independent work and finalization. Network/ref failures block rather than
substituting the last formal report.

## Ended round lifecycle owner

The serial worker resumes unfinished archived rounds' retirement before remote MR lookup,
then discovers closed/merged cutoffs, finalizes drained work and retires newly
published archives in the same sweep. Each round's retirement failure is isolated
and retried on the next sweep, including after restart or while GitLab is down.
One Cycle synchronization keeps a local set of attempted round numbers: existing
archives are attempted before lookup, while the post-finalization pass attempts
only newly archived rounds. Success and failure both count as an attempt for this
pass, avoiding duplicate reader drains without changing validation or deletion.
Before calling retirement, it reads the exact round's durable `retirement_status`.
`complete` skips the maintenance owner, reader drain, inventory, archive hashing
and journal writes, including on startup after a restart. Archived alone and
legacy all-deleted journals without scope verification never authorize this skip.
Read failures keep the existing per-round failure/retry boundary. Completed
rounds remain in MR discovery so reopening still creates an independent round.
When online or reviewed offline retirement starts releasing pending candidates,
`RetirementClaims` durably invalidates completed same-Cycle scope proofs that
retain shared material before isolation. Cycle-wide formal markers do not exclude
recovery consumers and are not used to narrow this invalidation. Those shared
owners resume ordinary retirement on a later sweep;
unchanged completed rounds require no periodic file audit.
Reopened rounds keep distinct task/Build ownership. HTTP repair still obtains
only registered required SHAs; it cannot reopen ended input intake.

A Build request waiting for `ensure_cycle` temporarily suspends its reader lease:
no old analysis access occurs during that wait. Required-SHA requests take queue
priority and defer retirement to the ordinary sweep. The request reacquires the
lease before retrying registration, which rechecks cutoff/round at commit. This
prevents a request from waiting on the serial worker while that worker drains
the same request.

HTTP Build repair is no longer inside a blanket request lease; registration still
rechecks cutoff on retry. Direct callers already holding a coverage lease may use
the existing temporary suspension, whose reacquisition is bounded and cannot grant
access during a destructive window. Old-round retirement namespace checks include
only owned Build pointers/attempts, so new-round publication alone cannot strand
an interrupted journal. Shared dependency closure is freshly checked on resume.
