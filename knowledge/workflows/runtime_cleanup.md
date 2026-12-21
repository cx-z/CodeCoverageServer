# Runtime cleanup workflow

## Entry

Production bootstrap creates `RuntimeCleanupManager` around the existing `RuntimeDataCleaner`. Production bootstrap installs deferred TERM/INT handlers before acquiring the runtime lock or constructing the listener. Signals during startup record intent without interrupting synchronous cleanup; a pending stop skips worker startup/serving and closes owners after cleanup returns. After the listen socket binds, it recovers interrupted analysis state to queued, runs one synchronous cleanup before workers or HTTP serving, then starts a 24-hour in-memory timer. Admin Session or operator GET/POST `/api/v1/maintenance/cleanup` exposes bounded status and asynchronous manual triggering. Restarting the process resets the timer.

`cleanup_runtime_data.py` remains the offline audit/fallback: it loads the same RuntimePaths from the default or explicit `--config` deployment JSON, defaults to dry-run, and only `--apply` deletes.

## Call chain

```text
server bootstrap -> RuntimeCleanupManager -> RuntimeDataCleaner.run_online
  -> verify the server-owned RuntimeProcessLock
  -> pause AnalysisScheduler and wait idle
  -> CoverageStore maintenance guard
  -> allow queued generations, reject running state
  -> dependency-driven plan/publication/deletion

offline CLI -> ServerDeploymentConfiguration -> RuntimeDataCleaner.run
  -> acquire RuntimeProcessLock before planning (apply only)
  -> read-only SQLite lifecycle snapshot
  -> CoverageReportStore latest-success verification
  -> result-kind/path/identity verification
  -> RetainedBuildEvidenceStore scoped single-Build verification
  -> current SQLite Run and candidate file identity verification
  -> retention set and deletion plan
  -> queued/running state recheck (apply only)
  -> all-file identity preflight (apply only)
  -> publish retained evidence
  -> recheck each file identity and delete exact candidates below runtime_root
```

## Persistence

Independent MR Build references below `analysis/build-evidence` are validated against immutable completion, SQLite Build/Run ownership and on-disk metadata before their source result is protected. These references never authorize additional profile/artifact deletion. An unproven reference conservatively prevents that Build's generation cleanup. The pointer is published under the existing analysis/runtime-lock boundary; cleanup sees a stable writer-free snapshot.

The only cleanup-specific persistent data is completion-protected evidence below `analysis/retained-build`. Timer/status state is intentionally process-local. Evidence is bound to the Cycle, Build, input set, and exact Run identities. Publication and retry fsync the complete directory-entry chain before evidence can authorize deletion. Superseded valid evidence is removed with its obsolete single-Build result. No SQLite row is added or changed. The server and each offline analysis CLI hold `state/server.lock`; the file contains no credential.

## Success and failure

Success records aggregate counts and byte totals. Online POST returns before cleanup runs; repeated requests coalesce. The server keeps listening, while analysis execution and storage mutation are serialized around the destructive window. Apply holds the runtime lock for snapshot, plan, publication, and deletion, and publishes durable evidence before removing incorporated profiles, non-coverage artifacts, or old complete generations. Incorporated Runs must still match their SQLite ownership, state, payload, and metadata identities. Actual raw/indexed Run payloads and removable Build artifacts must match the size/SHA-256 incorporated into the successful result while planning and around evidence publication. Directory candidates also bind their complete relative tree and file identities.

Process-local status keeps aggregate counters and at most 20 skipped-item samples. `last_trigger` is the active or most recently completed attempt; one coalesced manual follow-up is exposed separately as `pending_trigger`. Shutdown cancels only waits for the analysis-idle and storage-mutation barriers. After the storage guard is acquired, shutdown joins the cleanup so quarantine validation/deletion is not interrupted. Active production analysis is terminated as one owned process group and the scheduler is joined within a bounded grace period; `server.lock` remains owned unless termination is confirmed. Its lease is inherited by analysis subprocesses, preventing a crash or SIGKILL of the server from allowing a replacement service or offline cleanup to overlap surviving analysis. A report reader that captured the previous latest-success identity may reload and validate the newer identity once if cleanup removes the stale generation.

Final deletion traverses from one opened runtime-root descriptor with `O_NOFOLLOW`. It atomically renames each candidate into an invocation-private quarantine below `analysis`, revalidates the isolated file or complete tree, and only then removes it. A concurrently replaced entry is retained in quarantine or remains at its original name, and an ancestor-path swap cannot redirect deletion outside the runtime root. Superseded evidence is quarantined before its obsolete source result. A missing latest report, wrong result kind, database drift, candidate-byte drift, invalid completion, ambiguous reference, running task, uncoordinated queued task, held service lock, path escape, symlink, or publication failure causes conservative retention or a bounded cleanup error. The last report and existing business metadata remain untouched.

## Related code and tests

- `ioscoverage/lifecycle/cleanup.py`
- `ioscoverage/lifecycle/manager.py`
- `ioscoverage/lifecycle/runtime_lock.py`
- `ioscoverage/lifecycle/secure_delete.py`
- `ioscoverage/storage/retained_evidence.py`
- `ioscoverage/analysis/single_build/analyzer.py`
- `tests/lifecycle/test_runtime_cleanup.py`
- `tests/lifecycle/test_runtime_cleanup_manager.py`
- `tests/analysis/test_single_build.py`

Cleanup resolves each incorporated payload from its hash-validated metadata via the fixed profile-format mapping. An indexed aggregate is one actual Run; its source list cannot authorize deleting a separate original Run or a different Build. Existing completion protection, SQLite rebinding, retained publication, quarantine and replay rules apply equally to indexed payloads.

P1 protects Cycles containing non-LLVM Builds from LLVM compaction eligibility, including unknown platform/engine values. Android APK/bundle/exec inputs remain intact; full Android lifecycle policy is T14. Existing iOS retained evidence and deletion barriers are unchanged.

## Android failure diagnostics

The process adapter archives stopped, owner-scoped Android staging under
`analysis/.failed/android-attempt-<cycle>-<attempt>`. Bootstrap recovers owned
staging under the runtime lease before starting analysis. The parent queues a
confirmed stopped attempt with its original failure time when archival I/O
fails. The online diagnostic retention thread retries that record before
scanning already recorded attempts and expires only the closed attachment
directory after 72 hours,
using the durable failure timestamp. The bounded failure record is permanent.
A07 uses the same cutoff for the diagnostic edge of its exact Cycle, including
when a physical expiry sweep has not run yet. Published report, history, and
recovery protection remains in the A07 proof. Unknown staging and legacy failed
dependencies keep the existing conservative behavior. See
[diagnostic lifecycle](../../docs/android_consumed_intermediates.md#failed-work-and-logs).

## Explicit Android independent cleanup

`cleanup_runtime_data.py --android-independent --plan <private-file>` routes only
to `lifecycle/android_independent_cleanup.py`, never to LLVM/online cleanup.
`storage/android_selection.py` supplies the same proof to reports and planning.
Apply requires the exact reviewed schema-1 plan, stopped service/drained readers
and runtime lock from before replanning through quarantine deletion. All surviving
formal/history/current-independent recovery dependencies are protected. Unresolved,
staged, pending or running work blocks deletion. Candidates and keepers bind full
trees; originals stay intact. Android passes the required retained tree into
`SecureRuntimeDeletion.delete_tree`: after isolation, it verifies that keeper and
then the isolated candidate before removal. Keeper drift aborts with the candidate
preserved in quarantine. Existing LLVM callers omit this optional prerequisite.
Proof limits, atomic audit publication, execution and
recovery: `docs/android_independent_cleanup.md`.

Independent output contracts are versioned: raw/1 requires no formal display files; legacy full contracts retain their original comparison. Current-independent recovery derivation preserves the formal input's `independent_format` (absent for legacy), so different publication duties cannot lose dependency protection. New raw pairs still require a nonempty exact-fact proof, original-input binding and independent offline tree revalidation. See `docs/android_independent_storage.md`.

`android-formal-raw-reference/1` adds an explicit exact current-raw dependency.
Cleanup strips formal-only format/reference fields before deriving expected raw
inputs and requires the referenced input/completion/export plus full output tree
to validate. All surviving formal/orchestration, historical and failed-attempt
dependencies remain protected; a missing explicit current raw blocks the Cycle.
Legacy full/raw-1 formal derivation remains unchanged. No online cache authorizes
this proof or deletion; candidate/keeper trees still revalidate after isolation.


Formal current-raw derivation and selection preserve the exact intermediate
policy. The offline cleaner protects the original completion identity and its
declared outputs. The diagnostic expiry above applies only to managed closed
attachments and their diagnostic references. See
[consumed intermediates](../../docs/android_consumed_intermediates.md).


`android-formal-fixed-reference/1` extends the same exact current-raw dependency
to all fixed roles. Recovery strips the same two formal-only fields and preserves
independent/structure/consumed policies. Full offline resolution verifies physical
fixed roles and logical graph; every surviving formal/history/recovery/failed
attempt protects the whole independent. Broken closure blocks deletion, and
candidate/keeper reproof after isolation remains mandatory. The same raw edge can also close through the versioned same-Build fixed namespace
described below; online views never authorize deletion. See
`docs/android_formal_fixed_storage.md`.

A03b1 `inputs.fixed_storage: android-independent-fixed-reference/1` preserves
raw/1 local raw/classification/merged-exec duties and replaces fixed local roles
with completion-bound `fixed-reference.json`. `storage/android_fixed_contract.py`
resolves only `android-fixed/<cycle>/<build>/<fixed-input-sha>`;
`analysis/android/fixed_storage.py` publishes/validates/re-fsyncs exact staged bytes
before dependent success. Identity binds all non-Run producer inputs; manifest
binds class/source/selection and engine binds helper/ASM/JDK/policies. Object
completion binds physical roles, descriptor retains logical graph identity.
Formal/current recovery and history resolve through exact independent completions.
Evidence/selection compare resolved full facts. Offline cleanup retains all fixed
objects, binds complete dependency trees and verifies them again after candidate
isolation; unknown objects/staging are not collected. MR discovery remains local,
full object/graph scans remain within the existing cold Future/two slots, hot
views stay frozen. Legacy local duties remain mandatory. A03b1 alone reuses persistence. A03b2
adds pre-helper exact-object validation and re-fsync in `fixed_storage.lookup`,
using the same `android_fixed_contract.resolve_object` as full reference readers.
Only exact absence generates a graph; invalid existing objects reject. The
helper skip mode omits graph extraction/TSV only, fresh classification streams
the bound gzip/descriptor with original facts, and externalize explicitly binds
that external graph while comparing every other staged fixed role. Necessary
independent Java/OR remains; formal/replay remain zero Java. Paired helper source
and install identities are mandatory. Full cold MR validation/selection and
offline dependency protection retain their existing owners. See
`docs/android_fixed_storage.md` for roles, durability, compatibility and rollback.

Exact-hit bundle role reuse affects private producer staging. Offline A07 still
walks and reproofs every physical role in the pinned fixed tree, including all
bundle indexes and snapshots, after candidate isolation.

A03b3 clones have one independent inode per fixed object. A07 continues binding
the full fixed tree for each fixed completion. Physical extents shared by the
filesystem are released according to the lifetime of all of its owners.


For `android-formal-evidence-delta/1`, offline formal dependency planning also
validates the reconstructed complete proof and declared historical owners. The
same exact current-raw edge closes through its fixed object; every surviving
formal/history/previous/recovery/failed dependency remains protected. Selection
still compares complete independent facts/provenance. Fresh candidate/keeper/
object tree reproof after isolation remains mandatory; no object collection or
automatic policy is added. See `docs/android_formal_evidence_storage.md`.


`android-formal-evidence-delta/2` stores only `resolution` in each ordered history
attempt; its current class/method are recovered from the corresponding missed
contributor position in the exactly bound current raw. Successful proof members
and rejection policy/reason remain intact. Delta/1 retains its original explicit
identity shape; mixed versions/roles reject. Complete schema-1 logical proof,
physical raw/fixed/history closure, publication durability, cold Future/two slots,
frozen hot/issued views and offline A07 revalidation keep their existing owners.
Real codec/contract source identities can require fresh independent/fixed objects;
no old result is rewritten or collected. Contract and compatible producer rollback:
`docs/android_formal_evidence_storage.md#positional-contributor-identity-delta2`.


Offline A07 validates every supported formal format, including delta/3, and
protects the full current/history/previous/recovery/failed closure even without
successful history contributions. Candidate/keeper/fixed reproof after isolation
remains mandatory. Dependency duties and rollback are defined in the
[formal evidence contract](../../docs/android_formal_evidence_storage.md#fixed-rejection-role-delta3).

New result-local raw tables retain the same whole-independent/fixed/current/history/recovery closure. Offline selection.validate proves the complete new raw logically as well as physically, independently of online state; post-isolation keeper/fixed rechecks remain mandatory. No migration or retention policy changes. See [raw storage](../../docs/android_raw_storage.md).

Both compact raw policies, including `android-raw-sources/1`, require policy/bytes agreement in stateless candidate and keeper proof. Complete physical rebinding cannot bypass that codec check or offline dependency/post-isolation validation. See [raw storage](../../docs/android_raw_storage.md).

The class-table policy `android-raw-classes/1` retains complete raw/fixed/current/history/recovery closure. Offline candidate/keeper proof validates every new table/reference and the complete restored logical document, with original stale-plan and post-isolation rechecks. No online proof authorizes deletion. See [raw storage](../../docs/android_raw_storage.md).

The `android-raw-occurrences/1` policy retains the entire raw/fixed/current/history/recovery closure. Stateless candidate and keeper proof validates strict arrays plus the whole restored logical document, retaining policy/coordinate P2 rejection, stale-plan and post-isolation keeper/fixed checks. Online state grants no deletion authority. See [raw storage](../../docs/android_raw_storage.md).

The Android [Build source projection](../../docs/android_build_source_projection.md) is a required formal output when the policy is present. Offline proof validates the complete projection and retains its exact current raw, shared fixed snapshots and historical completions. Failed attempts retain the same dependency closure.

## MR line-state candidate verification

The versioned facts under `analysis/mr-line-state` are independent of original evidence for the MR view. They carry fixed Git source anchors and are outside both cleaners' candidate namespaces. Existing LLVM independent pointers and retained Build baselines, and JaCoCo's formal, historical, recovery and exact-keeper closure, still protect their referenced results. The compact state alone cannot authorize deletion.

Run the isolated acceptance in [MR evidence retirement](../../docs/mr_line_state.md) before treating a candidate as retired. Temporarily quarantine the exact candidate in a disposable runtime, restart the reader, compare the row decisions, summaries, measurement eligibility and source restoration, then restore it to audit dependencies through the engine's existing dry-run. Formal and analysis dependency protection still governs any subsequent apply.

## Automatic final MR retirement

The serial repository worker invokes `MRRoundRetirement.run_online` after archive
publication and on startup/periodic sweeps for existing archives, before GitLab
observation. It is separate from ordinary LLVM/A07 compaction and does not need
an offline apply. Existing `/1` ledgers resume exactly, then the automatic `/2`
inventory adds omitted attempts and checks actual residual files.

The repository worker attempts each round once within a Cycle synchronization,
including failures; newly finalized archives still retire in that same pass.
The next full sweep starts after its normal interval following completion of
that sweep's discovered work, independently of later explicit queue traffic, so
a slow maintenance sweep does not immediately repeat or starve discovery. All retirement proofs and
reader-drain requirements remain in the existing retirement owner.

The service runtime lease, serialized scheduler pause/idle proof, shared
`RuntimeReaderGate` drain and storage mutation guard enclose planning through
post-deletion verification. Authorized coverage handlers lease their result read
through HTTP response; MCP leases authenticated tool execution after parsing.
Login/health/account and upload parsing do not lease old analysis. I/O idle timeout
is 30 seconds; reader admission/drain waits are bounded to five seconds. A failed
drain aborts the attempt before deletion and resumes admission/scheduling, without
expiring any actual consumer. Android diagnostic expiry takes the same mutation guard; repository Git
mutations share the serial worker. `mr_round_inventory.py` resolves finite namespace
ownership from Build/Cycle identities and distinguishes known other-owner attempts,
stopped owned attempts, unpublished orphan staging and unresolved failed data.
No age or archived flag alone authorizes deletion. Cycle-only/orphan release across
rounds requires every owning archive to fully validate.

The existing secure deleter journals exact identities/quarantine transitions and
rechecks archives, surviving shared consumers and small receipt files after
isolation. Ended stopped failures keep bounded audit, not a future recovery duty.
Android surviving formal/history/current/recovery edges retain their exact raw/fixed
closure and consumer proof. Periodic reproof releases it after its last consumer.
Unknown failed ownership or drift is a visible failure, not a whole-round blanket
retention policy. Archive/source reads survive retirement failures.

An independent inventory of actual remaining files must contain only the final
archive, receipt metadata or proved shared closure. Only that proof sets
`retirement_status=complete`; deleted candidates without it are
`verification_pending`. Interrupted journals, including old offline journals, are
resumed automatically before re-inventory. Deleted tree detail compacts to hashes;
no production data, backups or one-off acceptance records belong in knowledge.
The legacy exact offline CLI remains an optional repair interface. Protocol and
failure boundaries: [final archive contract](../../docs/mr_final_archive.md).

Ordinary LLVM cleanup still protects non-active round generations and never treats
an archived task as a reopened round's success. Automatic final-round retirement
owns release of those duties; live cleanup policy is unchanged.

`MRFinalizer.critical_work` is a thread-safe event owned by the guarded lifecycle
section. Repository shutdown cancels waits, but joins an entered publication/
retirement section beyond its ordinary Git-worker timeout. It cannot abandon
that thread and let the parent release `server.lock` during deletion.

Other-owner exclusion requires persisted Build/Cycle identity, not absence from
the retiring Build set. A separate physical scratch enumeration in the residual
pass catches omitted upload staging, including manifests written before Build
registration. Journal namespace drift is round-scoped for evidence pointers and
failed attempts; unrelated reopened-round publications coexist with recovery.
Surviving Android history retains its fixed keeper even after all redundant raw
objects have already been deleted. The last consumer ending releases that closure
on the owning round's next background pass.

`mr_retirement_claims.py` checks candidate namespace overlap against durable peer
journals before a new journal is admitted. Registered formal/orchestration trees
remain round-scoped even when all rounds are archived; Android does not release
other registered Builds merely because their rounds ended. An old journal's
missing foreign formal/orchestration keeper, or a candidate already deleted by a
legacy overlapping peer journal, requires exact candidate identity, durable
deleted/no-isolated-material proof and full peer archive/lifecycle/cutoff reproof.
The bounded `_peer_deletions` audit records that release. No absence-only waiver
applies to archives, arbitrary keepers, recreated names or damaged peer archives.
The scan can finish a later round while an earlier one transiently fails, then
resume the earlier journal without changing its original candidate identities.
