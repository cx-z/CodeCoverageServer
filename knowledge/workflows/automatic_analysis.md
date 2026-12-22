# Automatic analysis workflow

1. **Entry:** valid Run, pending-Run promotion, or admin/operator retry.
2. **Call chain:** on both platforms, the input store commits the Run or Build and any pending promotions with the generation via `AnalysisStateStore.request_in_transaction`. The HTTP route calls `AnalysisScheduler.notify_persisted` after commit. Admin/operator retry still uses `AnalysisScheduler.request_analysis`. The worker claims the durable generation and runs the process-isolated `CycleAnalysisOrchestrator.analyze`.
3. **Persistence:** generation and small latest-success references in SQLite; immutable stage outputs under root `analysis/`.
4. **Background behavior:** one global scheduler worker; new generations arriving during a run coalesce into one subsequent latest snapshot. Each production attempt owns a separate process group containing the orchestrator and its LLVM/Git commands. That execution chain inherits the server's runtime-lock lease, so runtime ownership survives an unexpected parent-service exit until the last analysis process exits. Coordinated cleanup may pause new claims only after the active analysis completes; queued generations remain durable and resume afterward.
5. **Success:** state points to a completion-validated orchestration and Cycle result. The report API reads that latest success.
6. **Failure:** stable stage/code/message are saved, the Run and old latest success remain, and there is no unbounded retry. If the analysis leader exits before a child command, the remaining process group is terminated and confirmed empty before scheduler-idle publication. A termination failure is fail-closed: the durable generation remains `running`, the scheduler retains runtime execution ownership, and cleanup plus subsequent analysis stay blocked. Only after the group is proven absent may the failure be persisted and the scheduler become idle; failure-persistence exceptions therefore cannot authorize cleanup while a process remains. Coordinated SIGTERM shutdown uses the same bounded group termination; SIGKILL or a crash cannot release the inherited runtime lease while an analysis process remains. A cancelled generation remains recoverable instead of being recorded as an analysis failure.

The orchestrator snapshots all Build/Run rows, selects current by Cycle `head_sha`, resolves the Cycle project's registered repository, independently analyzes each Build, creates current diff, and accumulates source regions. After cleanup, incorporated Runs are accepted only through completion-verified retained Build evidence; a later same-Build Run merges with that Build's retained profile baseline, while different Builds remain independent. Tests: `tests/server/test_automatic_analysis.py`, `tests/analysis/test_orchestrator.py`, `tests/lifecycle/test_runtime_cleanup.py`, `tests/lifecycle/test_runtime_cleanup_manager.py`. Guides: `docs/automatic_analysis.md`, `docs/runtime_data_lifecycle.md`.

The current diff and every historical Build normalize LLVM paths against that Build's fixed Git tree. A whole export with code regions but no mapped project region fails the generation at `current_diff` or `cumulative` with `coverage_path_mapping_failed`; it cannot publish a false all-unmeasurable report. An admin/operator retry after deploying the mapping fix reuses immutable Build/Run inputs and recomputes the versioned orchestration, diff, and cumulative results. The orchestration identity must change too: it checks for a complete prior result before calling either downstream analyzer. The last completed report remains the latest success during failure and retry.

New Debug packages use repository-relative coverage paths: exact names are checked against each Build's fixed Git tree without selecting a checkout root, and regions/segments pass fixed-blob coordinate checks. Relative and legacy absolute exports can accumulate in one Cycle through conservative cross-Build region inheritance; profiles from different Builds remain separate. Local absolute paths retain symlink resolution. Differently named legacy absolute-path checkouts require the project's startup-fixed `compiler_repository_names` allowlist (default: registered repository basename). One unique allowlisted root is selected against fixed Git paths, then reused by directory-boundary prefix stripping. Exceptional paths are checked for a second valid root; a one-time Git-path ambiguity index prevents prefix reuse from hiding a later nested valid split. Unregistered names are never automatically inferred. Mapped regions/segments pass the same fixed-blob coordinate checks. External/generated paths without a Git match stay unmapped. A successfully mapped zero-count changed region remains `uncovered`; mapping success never creates positive hit evidence. The directory-name policy participates in orchestration, diff, and cumulative identities so a configuration change cannot bypass revalidation through a cached success.

If formal selection fails with no current Build or no analyzable current-Build Runs, the same background attempt independently validates/analyzes ready Builds that do have valid Runs. Each successful LLVM result gets an atomic, fsynced completion-bound reference through `storage/build_evidence.py`; a local failure does not prevent attempts/publication for the other eligible Builds. The producer records all LLVM outcomes in `independent-builds.json` and surfaces the first failure as `independent_build` with its actual code. Only after the entire independent pass succeeds does the attempt return `input_readiness` with `current_build_not_found` or `current_build_has_no_analyzable_runs`. Android's own JaCoCo validation/publication pass emits the same readiness stage only after it completes; its execution errors propagate normally. Both paths retain the previous formal latest success and never fabricate a current report. The display helper uses this producer outcome, not a latest-Run receipt or engine-specific evidence discovery. Legacy `build_selection` failures remain Failed until a new attempt establishes the outcome. MR projection may continue reading successfully published evidence even when another Build fails. Tests: `tests/analysis/test_independent_mr_evidence.py` and `tests/analysis/test_android_structure_storage.py` exercise production scheduling, publication and readers with controlled tool boundaries.

P1 engine dispatch occurs before input selection, independent-evidence publication or any LLVM analyzer call. Android dispatches to analysis/android only with the validated operator-owned helper installation; otherwise it returns engine_dispatch/android_analysis_not_available, preserving input and previous success. Unsupported persisted engine combinations fail closed. The installed helper validates each exec against same-Build originals and publishes completion-protected JaCoCo line evidence; cross-Build inheritance/MR projection remain T11/T12.

One first analyzable Run or one Build that promotes any number of matching pending Runs adds one generation. Pending uploads, Build registrations with no promotions, and exact input replays add zero. Notification leaves generation unchanged. If the process stops after commit or the HTTP notification fails, startup discovers durable queued work and recovers interrupted running work. A notification read failure is logged while the committed receipt is returned. The existing notification event names carry `phase=notify_persisted` and the originating `notification_trigger`. On success, `trigger` and `requested_generation` describe the same SQLite state read by the notification, which may reflect a newer input.

Android dispatch precedes LLVM orchestration workspace creation. Android owns
its own publication staging. The shared orchestrator lazily creates a workspace
on an error that needs a bounded `cycle-latest/.failed` record.

The process adapter allows a new analysis after confirming the previous process
group is absent and archiving its owned Android diagnostic workspace. Startup
relocates managed remnants only after acquiring the runtime lease. This
changes the lifetime of unpublished attachments and leaves published recovery
paths tied to the existing completions.

## Testing rounds

The scheduler queues durable round task IDs and passes the actual Cycle and
explicit round to orchestration, including through the production process
boundary. Snapshots filter Build/Run ownership before platform dispatch. Current
round report state starts empty on reopening, while old cutoff tasks can drain
or be explicitly repaired. Archived rounds cannot be claimed/retried. Ordinary
input notification also wakes accepted older-round pending promotions.

During final MR closing, a queued durable generation is re-notified without
incrementing it; a lost HTTP wake-up cannot strand accepted work. Scheduler
maintenance owners serialize pause/resume pairs across ordinary cleanup, final
publication and retirement. Stopped failures remain failed and enter terminal
archive audit rather than being converted into analysis success or a permanent
recovery consumer. A reopened round retains its own queue/task identity.

Deployment platform capabilities are fixed with the parent registry snapshot.
The production worker revalidates OS/registry membership before trusted dispatch;
Android-only execution has no developer-directory requirement or Xcode command.
The scheduler, process-group termination and inherited runtime lease keep their
existing ownership contract. See `docs/platform_deployment.md`.

The process worker starts with the current server source root as its own cwd.
A service launched from another directory still imports the matching worker;
this does not require installing the package or setting PYTHONPATH, and does
not change the main process cwd, registry snapshot or lock inheritance.

Optional memory observation starts only after actual worker creation and records the claimed generation, round and existing attempt. The stage channel does not replace registry/platform/lease revalidation or process-group absence proof. Monitoring failure cannot publish scheduler idle or release ownership. See [memory](../modules/memory.md).
