# Final MR archives and automatic retirement

Closed and merged MRs end a testing round. The serial registered-repository worker
records a durable input cutoff before fetching fixed objects. Receipt commits and
cutoffs use the same SQLite writer ordering. Inputs committed before the cutoff
remain obligations; new Builds and Runs are rejected with HTTP 409
`cycle_round_ended`. Exact replay validates the uploaded bytes and original
identity, acknowledges the earlier receipt, and never schedules analysis.

## Retained result

`analysis/mr-archive/<cycle>/<round>/<archive-id>/` contains a versioned completion,
one MR view and the fixed head source blobs for its displayed files. The completion
binds the full output set by size/SHA; its exact bytes determine the archive ID.
The view contains all changed rows, reasons, partial states, measurement facts,
existing provenance, final annotation overlay and audit records. Original Build/Run
receipt fingerprints are small control metadata. The archive keeps a small formal
origin reference, **not a copy of the formal Build report**, full Build source,
LLVM export, method graph, profile, exec, APK, bundle, Mach-O or dSYM.

The finalizer uses a fresh instance of the existing MR resolver/projector and
shares the server resolver's two cold projection slots. It
pauses the existing scheduler only after accepted work can drain, holds runtime
ownership and the mutation guard, restores ordered annotation cursors, verifies
the final version again, publishes and fsyncs all archive files, and reads every
file back before committing the SQLite archive reference. Publication is separate
from analysis success; it does not invent a successful generation or update the
old coverage evidence time. A remote MR GET is a last observation, not a lock on
GitLab. Different versions or reopening observed later create a new round.
Scheduler-idle and mutation-guard waits receive repository-worker cancellation,
so shutdown can stop that owner before cancelling the analysis worker.

Accepted queued/running generations must drain through the existing scheduler and
process-group boundary. A stopped historical failure is not a live recovery
consumer. Pending unknown-Build receipts, quarantined/unanalyzable inputs and
stopped failures receive `unprocessed_round_ended`/error audit in the final
archive; original receipts and analysis failure/success records are not rewritten.
There is no timeout-based success or forced successful generation. A succeeded
selection that no longer matches the final head first queues the existing final
readiness pass. A never-tested MR keeps its ordinary diff-only/null ratio.

The finalizer first attempts the complete existing MR resolver/projection. A
verifiable view keeps all row/provenance/partial/mark semantics with an error audit.
If coverage evidence or the projection cannot validate, the existing fixed-diff
projector supplies the exact final file/line inventory and source, all rows become
`unknown`, report and percentage remain null, and the archive explicitly records
`coverage_unavailable`. It never presents an older formal report as the final MR.
Unresolved annotation cursors stay in the audit and do not acquire unproven final
locations or start tracking in a reopened round. Missing final fixed Git/source,
unverified remote refs, archive publication/readback failure and live processes
still prevent publication and are retried with a visible bounded failure code:
the final file/line inventory cannot be invented.

## Reading

- Cycle summary: `GET /api/v1/cycles/<id>/mr-presentation`; use `?round_number=N`
  for an earlier archived round. Normal detail identities continue to bind
  `page_version`, `presentation_id` (the archive ID), and `file_id`.
- Cycle metadata and views expose safe `archives` links for earlier rounds.
  Archive rows are read only, never issue mark permissions, and distinguish
  archive time from evidence time. The ordinary refresh interval becomes a
  60-second reopening check.
- Formal `/report` and `/report/files/...` for an archived current round return
  HTTP 410 `report_retired` with an MR archive URL. Full Android Build source
  shares that retirement boundary. A damaged archive returns `mr_archive_invalid`;
  neither Web nor MCP silently substitutes an old formal report.
- MCP `get_coverage_summary` accepts optional `round_number`. File/line tools can
  use the issued archived presentation ID, including after reopening. Archived
  summaries keep `formal_report: null`; lifecycle, time, identity and history links
  are separate fields. ACL checks precede every archive/source read.
- Extension schema 2 retains its exact response contract, category-only mapped
  statistics and successful-report prerequisite. Its adapter uses the small
  original report reference only for compatibility, while rows come from the final
  MR archive. Every extension archive request revalidates the live MR, page version and
  all three refs. Existing DOM row identity checks remain mandatory. Network or
  version uncertainty fails closed; independent Cycle archive reading is offline.
  Extension summaries/details only authorize the current round. Remote reopening or
a newer ended diff version rejects archived summaries/details even before the
background observer advances the local round. Issued live details also expire
when their local round becomes archived. Reopening expires
  both historical archive details and previously issued live detail identities,
  even when GitLab page version and all three refs remain identical.

Cold archive validation shares the resolver's existing two slots, single-flight
Future ownership and bounded immutable cache. Requests copy only response fields
or the selected detail; MCP paging reuses the validated snapshot and projects only
selected rows. Eviction/restart performs the full archive validation again; cold
reads still require no Git mapping or coverage tools.

## Rounds and registration

SQLite v9 adds `cycle_rounds`, round ownership on immutable Build/Run rows,
exact pending-Build exceptions, and a retirement journal. Legacy rows are assigned
round one without assuming an ended MR or rewriting completion/input identities.
Scheduling and annotation state use a distinct durable UUID task identity for each
round; round one retains the original Cycle UUID as that task key. The stable
project/MR Cycle remains unique. Analysis snapshots, current Build selection,
latest success, independent discovery, compact facts, marks and caches are scoped
to the selected round. Old blocked tasks keep their own snapshots and can drain
after a newer round opens.

Reopening requires a new Build. `GET /api/v1/cycles/<id>` returns
`round_number` and `round_confirmation`. Prepare freezes that confirmation in its
private build context; registration sends it as a separate multipart text field
`round_confirmation`, **not in the immutable manifest or SDK metadata**. Later
rounds reject a missing/stale confirmation with HTTP 409
`round_confirmation_required`. They reject unknown/old-Build new Runs with
`round_build_required` and do not create pending inputs. Round one's original
pending-before-Build protocol remains supported. An accepted pending receipt
reserves its Build ID to its original round; using a new round confirmation cannot
move that identity (`build_round_conflict`, HTTP 409). Promotion is round-scoped,
and snapshots reject inconsistent Run/Build round membership rather than importing
or silently dropping it. Updated iOS and Android packaging
tools carry the confirmation; old prepared contexts cannot be rebound to a new
round. Existing SDK Run formats and strict receipt echoes remain unchanged.
HTTP 409 remains a failed upload; it does not authorize local success/deletion.

## Exact administrative repair

With the service stopped, inspect or retry one explicit round:

```sh
python3 -m ioscoverage.cli.manage_mr_round CYCLE_UUID ROUND status
python3 -m ioscoverage.cli.manage_mr_round CYCLE_UUID ROUND retry
python3 -m ioscoverage.cli.manage_mr_round CYCLE_UUID ROUND allow-pending-build \
  --build-id BUILD_UUID --manifest-sha256 EXACT_SHA256 --actor OPERATOR
```

All actions also accept `--config /absolute/private/server.json` before or after
the action. Use the same configuration as the service; omission retains the
repository default, while an invalid explicit file fails without fallback.
The runtime lock and round writes belong only to the selected instance.

The last action permits only the matching cutoff pending identity and exact
manifest. Registration still validates its original artifacts, Git and pending Run
identity, updates the cutoff receipt set, and requests that round's analysis.
Closed/merged repository sync services the repair's immutable required SHAs through
registered fixed-only fetching before attempting pending-input finalization; it
never requires a surviving source branch.
There is no generic ignore/abandon/force-archive command. Startup recovers queued
round tasks; archived tasks cannot be retried.

## Automatic retirement

Normal `RepositorySyncService` startup and periodic sweeps (default 60 seconds)
resume unfinished archived rounds before remote GitLab observation, and retire newly
published archives in that same sweep. GitLab unavailability does not prevent
already archived rounds from retiring. Reopening and an older blocked retirement
have distinct task/Build ownership. No per-round authorization or offline command
is needed. `--disable-mr-finalization` deliberately pauses both lifecycle writers.

A round whose durable `retirement_status` is `complete` skips automatic retirement
before scheduler pause or reader drain. Startup also reuses that result; it does
not repeat an inventory or archive/file hash scan merely because the service
restarted. Missing, failed, prepared and `verification_pending` results still use
the full recovery path. Completed rounds remain visible to remote lifecycle
observation and reopening. This is a scheduling result, not permission to bypass
archive reads, exact receipt validation or an explicitly requested offline audit.

`MRRoundRetirement.run_online` verifies the service runtime lease, serializes its
scheduler maintenance owner, pauses claims and proves the analysis process group
idle, drains started HTTP/MCP requests, then takes the storage mutation guard.
Only authorized coverage report, file, MR projection/mark and extension handlers
hold an HTTP reader lease through their response. MCP acquires its lease inside
the authenticated tool call, after transport/body parsing, and releases it after
materializing the result. Login, health, account administration, idle sockets and
upload-body parsing do not consume this gate. Upload/register mutation still uses
the storage guard and rechecks the durable cutoff at commit; a request cannot
publish new closed-round data after waiting for maintenance. Registered Git repair
runs outside a coverage lease, and the retry rechecks intake at registration.

Socket reads and writes have a 30-second idle timeout. Reader admission and drain
waits each have a five-second deadline. An admission timeout returns HTTP 503
`reader_maintenance_busy` (MCP uses a retryable error envelope). A drain timeout
aborts that maintenance attempt with `reader_drain_timeout`, reopens admission,
resumes the scheduler and retains every real reader/dependency. It never treats
a still-running reader as expired or proceeds to deletion. Later background sweeps
retry normally. No deadline interrupts an acquired destructive window. Coverage
consumers wait outside the destructive window; health/login remain available.
Uploads/registration/marks finish or lose the cutoff race
at their durable commit boundary. Repository synchronization is serial with this
owner, ordinary cleanup shares scheduler/mutation exclusion, and Android diagnostic
expiry uses the mutation guard. Cancellation stops barrier waits; after acquisition
it cannot interrupt quarantine validation/deletion. Repository-worker shutdown
joins guarded publication/deletion even when it exceeds the ordinary Git-worker
join timeout, retaining the service lease until that owner finishes. External analysis/maintenance
processes must obey the existing `server.lock` lease.

The automatic inventory binds registered round Build/Run IDs, finite published
analysis namespaces, engine `.failed`/`.staging`, managed Android workspaces and
aborted publications for that archive round. Stopped owned attempts end their
recovery duty and keep only bounded error counts, sizes and tree digests. Empty
unowned failed directories also have no data consumer and are retired by exact
empty-tree proof. With all
producers/requests excluded, unowned **unpublished staging** has no receipt or
reader/recovery reference; queued jobs allocate fresh staging, so it is audited
and retired too. Known other-owner staging stays outside this round only when its Build/Cycle
identity matches durable storage ownership. An unregistered Build named in an
upload manifest is not an other-owner proof. Residual verification re-enumerates
physical scratch entries independently of the candidate list and accounts for
unexplained surviving files and bytes. Unattributed
failed data remains explicitly unresolved rather than being assigned by age; it
fails the scope verification without retaining unrelated proven candidates.
Cycle-only/orphan data is released across rounds only after every owning round's
archive fully validates. Historical upgrade backups are never traversed.

Whole formal/diff/cumulative/orchestration, independent/retained/fixed trees,
original artifacts/payloads and abandoned temporary files can retire. Old failed
summaries do not retain an entire analysis closure. Android still fully validates
each **surviving** formal/current/history/recovery consumer and its exact raw/fixed
closure. A stopped ended-round attempt is not such a consumer. Retained shared
objects stay in the post-isolation keeper set with validated dependency proof.
Their stored formal/orchestration markers are Cycle-wide and do not exhaust
per-object recovery consumers. When a peer journal has pending candidates to
release, `RetirementClaims` conservatively commits `_verification.complete=false`
for completed same-Cycle owners with shared retention before the first isolation.
Both online maintenance and reviewed offline apply do this under their existing
exclusive ownership; offline dry-run does not invalidate completion. Unrelated
Cycles and completed owners without shared retention stay untouched.
This invalidation survives a crash, and the ordinary later sweep re-proves the
remaining closure and releases newly collectible material. Unfinished journals
continue proving all surviving consumers on each resume. Small receipt/control metadata is preserved independently of whole
Build/source/report trees. Already absent original bytes are recorded as
`unavailable_before_retirement`, never counted as bytes deleted; replay still
validates the original receipt and uploaded content.

A durable exact journal precedes discovery invalidation and isolation.
`SecureRuntimeDeletion` verifies every candidate and archive/shared/receipt keeper,
atomically quarantines each object, rechecks keepers and its entire isolated tree,
and records isolating/isolated/validated/deleted transitions. A restart resumes the
original exact journal, including partial validated trees, before making a new
inventory. Namespace drift checks bind this round's Build evidence and owned
attempts, not all pointers/failures under the same Cycle. Unrelated reopened-round
publications do not block the old journal. Actual shared consumers are freshly
proved before resume, and raw/fixed keepers are derived from survivors even when
all redundant raw candidates were already removed. Registered formal/orchestration
outputs stay assigned to their own round even after every round is archived;
Android release likewise covers only that round's Build responsibilities. Before
admitting a new journal, peer candidate paths are checked for exact or ancestor/
descendant overlap. A conflicting journal must finish first; its original candidate
and quarantine identities are not replaced by a new plan.

An interrupted journal may have pinned another round's formal/orchestration as a
keeper. If that consumer subsequently retires, its absence is accepted only with
an exact peer candidate match (path, kind, size and complete tree digest/file hash),
a durable `deleted` transition with no surviving isolated object, and renewed full
verification of the peer archive, lifecycle revision and cutoff receipts. The same
proof can reconcile an already duplicated candidate from an older journal pair,
without deleting it twice. `_peer_deletions` retains the small provenance audit.
An arbitrary missing keeper, an unacknowledged deletion, changed identity or
damaged peer archive still stops recovery. The round's own archive is never
released through this exception. Android shared keepers continue to use fresh
formal/raw/fixed/history dependency proof. Recreated names, drift, symlinks or damaged keepers stop deletion with a
visible `retirement:*` reason and preserve remaining/quarantined bytes. Archive
reads remain available when retirement fails. The same-name/quarantine alias stays
bound to its original candidate across repeated isolation.

After journal deletion, a separate actual-file inventory classifies archive,
receipt metadata, proved shared data and residual bytes. Only an empty residual
and unattributed set yields `retirement_status: complete`; legacy all-deleted
ledgers report `verification_pending` until this check passes. Other states are
`pending`, `prepared`, `failed`, or `not_eligible`. The Cycle archive and MCP summary
expose the actual retirement state; archival alone never claims input deletion.
Deleted tree manifests compact to digests, while exact input paths, hashes,
error categories, archive/consumer bindings and recovery control remain. Logical
file bytes are not physical APFS free-space savings.

The legacy stopped-service exact plan/apply CLI remains an optional repair/audit
interface with its original conservative contract, not a prerequisite for normal
retirement. A legacy all-deleted ledger without a final scope proof or an interrupted ledger is automatically resumed and
then expanded by the actual automatic inventory; its candidate count alone never
certifies completion. The legacy apply result reports `journal_completed: true`,
`completed: false` and `verification_pending` until normal automatic scope
verification succeeds.

## Compatibility and recovery limits

Do not roll back to a pre-v9 server/database after receipt retirement or reopening.
After automatic retirement, readers must also understand `/2` journals and
explicit unavailable-input audit; older v9 receipt readers are not a supported downgrade.
Old database restoration must not overwrite newer receipts.
`python3 server.py --disable-mr-finalization` pauses lifecycle observation/finalization
writes while keeping the registered branch sync and all archive readers. Existing
cutoff/archived receipt gates remain enforced; enable the writer again to discover
reopened rounds. Disabling the writer must retain the archive reader, round gates and retirement-aware replay support.
Archive corruption requires a verified surviving copy/operator recovery; hashes
are not backups. Once inputs retire, the supported capability is reading the saved
MR result and source, not continuing an old Build, recalculating historical
coverage, reconstructing full formal reports or rerunning LLVM/JaCoCo.

The implementation and tests do not deploy this behavior, migrate a real runtime,
retire historical backups, or establish production space savings.
