# Final MR archives and offline retirement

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

Pending Builds, real analysis failures, unresolved annotations, invalid evidence,
unavailable fixed Git/source, and retryable projections block archival and retain
dependencies. A producer-certified `input_readiness` outcome after a complete
independent pass is the existing missing-input exception. When the final head or
latest current Build differs from the last formal selection, the finalizer first
queues `mr_finalizing` through the existing scheduler to certify that final input
selection; it cannot infer readiness from an old success. No timeout, last-success
fallback or force-complete operation bypasses obligations. A never-tested MR can
archive its existing diff-only view: report and percentage stay null and measurable
stays zero. Independent evidence alone does not invent a formal success.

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
  Extension summaries/details only authorize the current round. Reopening expires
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

The last action permits only the matching cutoff pending identity and exact
manifest. Registration still validates its original artifacts, Git and pending Run
identity, updates the cutoff receipt set, and requests that round's analysis.
Closed/merged repository sync services the repair's immutable required SHAs through
registered fixed-only fetching before attempting pending-input finalization; it
never requires a surviving source branch.
There is no generic ignore/abandon/force-archive command. Startup recovers queued
round tasks; archived tasks cannot be retried.

## Offline retirement

Retirement is explicit and separate from automatic LLVM/A07 cleanup. Stop the
service and drain HTTP/MCP readers before apply. Keep the audit plan outside the
runtime root:

```sh
python3 cleanup_runtime_data.py --mr-round CYCLE_UUID ROUND --plan /private/plan.json
python3 cleanup_runtime_data.py --mr-round CYCLE_UUID ROUND --plan /private/plan.json --apply
```

Dry-run reads without migration or runtime writes. Apply owns `RuntimeProcessLock`
from replanning through deletion and requires exact plan equality. It verifies the
archive keeper and complete candidate trees, prepares a durable ledger before
invalidating old independent discovery, then uses `SecureRuntimeDeletion` to
quarantine and verify each exact file/tree before deleting. The journal records
original and quarantine names plus isolating/isolated/validated/deleted progress.
Reapply the **same** reviewed plan after interruption before restarting ordinary
writers. New reference/recovery objects or queued analysis conservatively block
resume and retain the remaining data. Each resume repeats the planning checks for
legacy failed inputs, managed failed/staging attachments and certified diagnostic
keepers; it preserves the original reviewed candidate identities. Only a journaled validated
partial tree can resume using its remaining exact subset. Drift, recreated names,
unknown missing bytes, symlinks or damaged keepers stop deletion and preserve
quarantine. Unexpected empty quarantine directories can remain after interruption;
they are not new deletion authority.

Inputs keep manifest/metadata/upload hashes and SQLite receipts. LLVM retained
baselines and whole formal/diff/orchestration trees can retire once their duties
end. Android reuses full formal/current/history/recovery validation, releases only
explicitly retiring formal responsibility, and selects whole raw/fixed trees.
Surviving formal/history/recovery or shared fixed consumers retain their closure.
Pending/running work, unknown staging/recovery, invalid evidence and unresolved
failed attachments conservatively block the round. Completion-certified
`input_readiness` diagnostics containing only their bounded failure/independent
outcome summaries remain audit keepers and do not retain a future analysis duty. Git repositories/private refs,
toolchains, backups, logs, unrelated namespaces and archive trees are never
candidates. Logical deleted bytes are not a physical APFS space measurement.

## Compatibility and recovery limits

Do not roll back to a pre-v9 server/database after receipt retirement or reopening.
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
