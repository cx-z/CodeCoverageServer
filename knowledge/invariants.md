# Engineering invariants

These rules are ordinary-task stop conditions. A change that needs to violate one requires an explicit product/design decision, protocol or migration plan, and dedicated review.

## Identity and persistence

- Cycle ID and `base_sha` are immutable; `head_sha` may advance under the existing API.
- A Build is immutable after registration, including Git snapshot, `coverage_binary`, manifest, UUIDs, hashes, sizes, and actual artifact set.
- A Run remains tied to the Cycle/Build that created it. Optional indexed aggregation keeps one object/one Run in the existing table; its canonical metadata fingerprint binds the complete sorted source declaration. Provenance never creates source rows, proves source/content equivalence or authorizes deleting another Run. A complete unknown-Build Run may remain `pending_build` and later be promoted.
- MR line marks are Cycle-owned. Fixed, ordered observations advance their confirmed Git locations. A confirmed edit/deletion ends a record permanently. The Cycle projection only adds a marked subset to uncovered rows and binds writes to the issued evidence and observation revision.
- Idempotent replay succeeds only for the same stable identity and content; conflicting content is rejected.
- Uploads use staging, size/SHA validation, fsync, and atomic publication before success. Both platforms recover post-rename orphans only after an exact path and byte match against the newly validated input. Recovery re-fsyncs the files and directories and preserves conflicting paths.
- Existing SQLite schema, triggers, meanings, and runtime paths are not silently migrated or reinterpreted.
- `project + mr_iid` identifies one Cycle when IID is present; equal IIDs in different projects remain independent.
- A developer can enumerate or read a Cycle only after that platform account submitted the MR through Web. Multiple submitters share the same Cycle; legacy relation-free Cycles remain admin/operator-only until submission establishes a relation.
- User creation/status/password reset and Session revocation use short transactions. SQLite stores salted password material and Session SHA-256 only, never plaintext passwords or raw Session Tokens.
- Build and Run resolve project only through their Cycle.

## Analysis

- Each Build independently validates and merges only its own Runs.
- `.profraw` or `.profdata` from different Builds are never directly merged.
- The current denominator is the current Build's fixed `merge_base_sha -> git_sha`, never Cycle `base_sha` or a mutable branch tip.
- Git source comes from exact commit objects, not the working tree. Analysis never checks out, resets, cleans, stashes, merges, rebases, fetches, or creates worktrees.
- The separate server-owned repository-sync worker may fetch only registry-matched MR source/target refs and fixed commits into private `refs/ioscoverage/` refs. It does not mutate worktrees, ordinary branches, Cycle/Build/Run identities, report denominators or analysis generations. Git mutations are serialized, noninteractive, bounded and joined/cancelled on shutdown; no automatic pruning or maintenance may remove historical evidence objects.
- Every Git operation uses the repository registered for Cycle.project. Missing projects fail without fallback.
- Current positive region evidence wins. Historical positive evidence is inherited only when path/rename, Git line mapping, region range, function identity, and exact source bytes prove the region unchanged.
- The separate MR display projection may retain individual unchanged lines even when other lines in their former region changed. It uses fixed Git path/hunk identity plus line ambiguity checks and full same-Build line hits, never rewrites formal region decisions, Build/Run inputs or report denominators. Page-selected diff version and actual row three-ref identities must validate before display.
- The MR cold owner may publish verified compact line facts at immutable Git/source/engine anchors. Publish is additive and ordered with the annotation transaction. State can only remap through the fixed Git path and line proof. Compact facts do not serve as authorization to delete formal, independent, or retained Build evidence.
- Modified, new, copied, ambiguous, or corrupt regions do not inherit. Missing inheritance is uncovered, not guessed covered.
- Proven non-executable configuration/resource data and native source syntax are `not_measurable` in formal single-Build diff/Cycle analysis and in both mapped and strict MR display, with or without a matching Build. Source classification uses the complete fixed blob and excludes comments, whitespace, structural syntax, imports/directives and pure declarations. Exclusion must prove the complete physical row. Runtime expressions/initializers/default arguments, constructor execution, VLA bounds, unary casts and inline executable content are not excluded; ambiguous syntax requires the existing evidence rules. A directory name or missing LLVM evidence alone never proves a source file unmeasurable.
- `not_measurable`, `unknown`, and deleted lines do not enter the measurable coverage denominator. With a successful report, the separate MR display ratio uses its current `covered + uncovered` count rather than a Build denominator; zero denominators and source-only views without a successful report have no percentage.
- Analysis failure keeps durable Runs and the previous formal latest success. A missing/untested current Build may still publish validated independent same-Build evidence for MR display. Its atomic reference never rewrites a formal report or authorizes raw-input deletion; cleanup must protect its validated source result.
- Immutable analysis output is reusable only after its completion manifest and file identities validate. Changes to non-executable exclusions version the diff, Cycle and orchestration identities together; existing reports are never rewritten, and reanalysis publishes the revised counts in a new immutable result.
- Incorporated raw or indexed profiles may be removed only after a crash-durable retained baseline binds the exact Cycle, Build, input set, and Run identities to an intact `merged.profdata` and LLVM export. Existing evidence must be re-fsynced before it can authorize retry deletion. A later Run merges with that baseline only inside the same Build.
- The exact coverage binary remains available for future same-Build exports. Historical inheritance continues to consume independently produced per-Build exports and the existing strict Git/region proof.

## Scheduling and security

- Both platforms commit each first analyzable Run, or each new Build and its pending Run promotions, with one analysis generation in the same SQLite transaction. Pending uploads, Builds with zero promotions, and exact replays add zero generations. HTTP wakes the worker after commit. Its notification leaves the requested generation unchanged.
- Run upload success does not wait for LLVM and is not reversed by later analysis failure.
- One global worker runs one Cycle analysis at a time; generations coalesce new input without letting stale completion overwrite newer state.
- Online cleanup runs only while the server owns `server.lock`, the analysis worker is paused and idle, and the Cycle/Build/Run mutation guard is held. Queued generations are preserved; a running generation blocks deletion. HTTP serving remains active, and a report read whose stale latest-success generation disappears retries only the newly persisted immutable identity once.
- Shutdown may cancel cleanup while it waits for analysis or the mutation guard, but cannot interrupt quarantine validation/deletion after that guard is acquired.
- Production background analysis is isolated in a dedicated process group. Scheduler idle, failure persistence, and cleanup eligibility require proof that this entire group is absent. A termination failure keeps both the durable generation and scheduler owner running, blocks replacement analysis and cleanup, and prevents `server.lock` release. The worker and its controlled Git/LLVM/Xcode descendants inherit the same runtime-lock lease, so an unexpected parent-service exit cannot permit a new server or offline cleanup while analysis remains alive. Coordinated SIGTERM shutdown terminates the group and joins the scheduler within a bounded grace period.
- Operator, packaging, restricted Run upload, and GitLab credentials remain pairwise separate; Web users authenticate with independent HttpOnly Sessions.
- Packaging write credentials can only update a known Cycle and register Builds; known Cycle/Build review and fixed read-only reports remain permitted. They cannot list/create Cycles, manage users, retry analysis, or clean runtime data.
- Restricted Run credentials can only write probes and Runs; fixed read-only report endpoints also accept authenticated machine credentials, including packaging/run_upload, by explicit product decision. GitLab credentials are only for registry-matched HTTPS MR GETs.
- All runtime files derive from one explicit RuntimePaths root; requests cannot override paths, repositories, GitLab addresses, or Bundle allowlists.
- Operator relative path configuration is based on this server repository, never cwd. New analysis output references are relative to `analysis/`; legacy absolute references are rebound to the exact fixed local layout before unchanged identity/completion/hash proofs. Compatibility does not authorize external file access or cleanup. See `docs/paths.md`.
- Tokens, Authorization headers, multipart bodies, and secrets never enter logs, responses, HTML, SQLite, analysis evidence, or documentation.
- Callers cannot supply arbitrary repository, command, Git ref, artifact, report, or output paths.
- Public source and examples contain only fictional project identities. Real ProjectRegistry data, credentials, SQLite files, profiles, logs, and analysis output remain untracked deployment data.
- A publication candidate must pass `scripts/check_public_repository.py`, which scans tracked and non-ignored untracked files without printing matched secret bytes.
- Destructive cleanup is dependency-driven, confined to `RuntimePaths.root`, rejects symlinks, and requires continuous ownership of the shared runtime lock from before snapshot/planning through publication/deletion. Final traversal uses no-follow descriptors rooted at one opened runtime directory. Every candidate is atomically isolated into an invocation-private quarantine, then the exact file identity or complete directory-tree identity is revalidated before removal; a prior path or inode check never directly authorizes a later name-based unlink. Latest success is validated by exact result kind, layout, semantic identity, and output bytes. Incorporated Runs must still match SQLite; ambiguous, changed, or unproven data is retained.

## Android receipt boundary

- Registry schema 1 means ios/llvm; schema 2 permits only ios/llvm and android/jacoco. Historical project platforms are pinned in SQLite v5 and cannot be repurposed.
- Android optional schema-2 aggregation binds sorted exact sources to the full canonical metadata SHA, without virtual source rows, deletion authority or altered input retention. Packaging freezes the compatible contract into a new APK; Run credentials never probe capabilities.
- Android schema 2 Build/Run identities use no Mach-O placeholders. Pending promotion requires platform, app, variant and runtime agreement.
- Android and unknown engines cannot enter LLVM analysis or input compaction. A missing/invalid Android helper installation yields explicit analysis-not-available failure. A valid installation dispatches to the separate same-Build JaCoCo analyzer, never stub success.
- Explicit Android independent cleanup is separate from LLVM compaction and online
  cleanup. It may delete only whole later exact duplicates with an earlier verified
  same-Build Run-superset consumer and unchanged complete facts/provenance. All
  retained formal/history/recovery dependencies and original inputs remain closed.
  Apply requires a reviewed exact plan and offline runtime ownership/drained reads;
  the required keeper must validate again after candidate isolation and before
  removal. A failed keeper or isolated-candidate check preserves quarantine;
  unknown, staged, pending or running dependencies retain the data.
- Schema v5 rollback requires a consistent stopped-writer DB/registry/file snapshot; old service code must not read v5.

Intrinsic AGP exclusions are server-owned and explicitly indexed; they are not user-selected module exclusions.

Android formal raw-reference contracts consume the exact
durable current independent raw for their exact Build/actual Run-set/tool-policy identity.
Formal-only format/reference fields do not enter independent identity derivation.
All retained formal/history/recovery dependencies protect the exact independent
completion; raw-complete MR provenance uses the full raw export and its actual
independent input, separate from formal inherited decisions. Legacy raw-reference formal fixed data and
all full-source materialization remain local. New
`android-formal-fixed-reference/1` also binds fixed roles through that same exact
completion; missing/damaged fixed roles or logical graph reject its read. It
protects the entire independent and its optional exact same-Build fixed dependency.
MR-only local identity discovery does not validate external fixed-reference
data or authorize deletion. The existing Future/two cold slots own that full
validation before a new MR snapshot is issued; hot refreshes retain frozen
contents. Direct report/file and schema-1 reads keep full validation.
Missing bound external raw rejects the
formal read; no completion or historical identity is rewritten for recovery.


Android consumed-intermediate storage is explicit in immutable inputs.
Pruning is limited to the producer's private staging after the relevant facts
are durable. The v2 writer freezes the merged exec receipt before removing the
serialized copy. The v1 and legacy readers still verify declared physical
outputs. Formal current-raw derivation and selection preserve the policy
identity, and existing completion identities stay immutable. The exact
original Android APK, bundle and Run exec inputs remain retained.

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


`android-formal-evidence-delta/1` stores all ordered formal history attempts over
the exact current raw; raw counters/contributors and full source/diff duties stay
intact. Unsupported differences, malformed indexes/types/owners, mixed evidence
representations and logical mismatch reject. The complete canonical formal logical
SHA supplements the full physical raw/export/completion bindings. Formal-only
fields stay outside independent derivation; real producer sources are not disguised.
Publication/recovery and offline proof retain exact raw/history/fixed closure.
Contract: `docs/android_formal_evidence_storage.md`.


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

`android-formal-evidence-delta/3` gives the fixed rejection a unique exact-true
role, restoring only the bound supported history policy and
`no_applicable_compiler_proof`. Successful resolutions remain complete; positional
identity, first-failure stopping and the full schema-1 logical proof stay intact.
Each older format keeps its own strict roles. All delta versions retain full
raw/history/fixed validation, including history without successful contributions.
No producer-source identity is hidden to reuse an older raw/fixed object.

Android compact raw requires its explicit `raw_storage` policy, strict whole-table/index/coordinate validation and a full schema-1 logical proof. Actual parser bytes must match the complete physical raw export; logical SHA never substitutes for export/completion. Delta missed-contributor ordering, full physical/source checks and legacy duties remain. See [raw storage](../docs/android_raw_storage.md).

Canonical Android raw input policy must match its physical version, including source-table and contributor-only compact formats. The source table never substitutes for fixed source/root/module ownership. Full physical export SHA/size and complete logical proof remain distinct; row extensions conflicting with the new reference role reject. See [raw storage](../docs/android_raw_storage.md).

Class-table canonical raw shares only the complete typed `(class_name,class_id,class_sha256,smap_sha256)` binding within one immutable export. Methods stay per contributor identity; restoration, full identity/occurrence ordering, global coordinates and whole logical/physical proofs remain mandatory. Old raw roles never adopt new semantics. See [raw storage](../docs/android_raw_storage.md).

`android-raw-occurrences/1` changes only the occurrence representation to exactly [identity_index, original_line, covered, missed]. The first slot references the original contributor table. Strict original integer rules, full typed logical restoration, all table/order/use/global-coordinate duties, actual parser/export binding and legacy/P2/dependency protection remain mandatory. See [raw storage](../docs/android_raw_storage.md).

## MCP boundary

- MCP always authenticates a user credential; anonymous report access and machine
  scopes never imply MCP access. Queries and row writes preserve Web submitter/admin
  visibility. Both `mcp_read` and `mcp_line_mark` are required for a mark/revoke.
- User MCP secrets are shown once and persisted as SHA-256 only. Each request checks
  expiry, revocation and active account state. Disable/reset revokes them permanently.
- MCP accepts issued presentation/file identities, never caller-chosen source paths
  or Git evidence. File/line pages cannot mix presentations. Formal reports and
  Build/Run receipts retain their original meaning and immutable data.
- Concurrent exact mark replays may only acknowledge their own still-active UUID
  under the writer lock with matching version, evidence, creator and head. This
  cannot revive an ended mark or authorize a stale revoke/different mutation.

## Ended MR lifecycle

- Closed and merged durably close intake. Accepted queued/running work drains;
  stopped failures, quarantined and unprocessable inputs end with truthful audit,
  never a fabricated successful generation or permanent historical recovery duty.
- The final MR archive owns historical display. The existing resolver's complete
  view is preserved when verified. Unverifiable coverage becomes explicit final
  unknown/null over a complete fixed diff/source, never an old-formal substitute.
  Missing final Git/source or unverified refs still prevent safe publication.
- Publish/fsync/full per-file readback precedes the archive-reference transaction;
  only a verified self-contained archive can release old analysis dependencies.
- Reopening creates an isolated round in the same Cycle, requiring a new confirmed
  Build; old hits, marks, queues, caches and success do not carry forward.
- Exact replay validates original uploaded content and acknowledges only its
  receipt. It never schedules analysis or restores retired payloads. Missing
  bytes require exact retirement/unavailability audit, not an archived flag.
- Normal background scans automatically resume archive retirement, independent
  of remote GitLab availability for already archived rounds. Runtime ownership,
  serialized scheduler idle, actual coverage-consumer drain and mutation exclusion precede
  exact journaled quarantine/deletion. Surviving shared consumers retain validated
  closure and are rechecked until their last consumer releases it.
- Completion requires actual residual-scope verification, not just an all-deleted
  candidate journal. Errors are visible and retried; drift/keeper damage preserves
  remaining data. Source archives, backups and unrelated active data are never
  candidates. Contract: `docs/mr_final_archive.md`.
- Registered outputs keep their round ownership after every round is archived.
  New retirement journals cannot duplicate peer candidate authority. Missing
  foreign formal/orchestration keepers or legacy duplicate candidates require an
  exact durable peer deletion plus renewed archive/lifecycle/cutoff proof; absence
  alone never relaxes keeper or candidate validation.

Reader admission/drain deadlines cannot authorize destructive progress past live
consumers: drain expiry aborts maintenance and restores scheduling/admission.
Login/health/transport parsing are outside the coverage reader gate; socket I/O
has a finite idle timeout. Excluding other-owner scratch requires durable identity
proof, and unrelated reopened-round publications must not invalidate an old exact
retirement journal.

## Deployment capabilities

- schema 2 explicitly chooses a nonempty implemented platform subset permitted by
  the OS: macOS iOS/Android, Linux Android. Linux iOS, Go and unknown OSes reject.
- Every configured project belongs to that fixed set; reducing it cannot delete,
  reinterpret or migrate historical data. schema 1 keeps legacy macOS behavior.
- Only enabled platform dependencies are prepared/executed. Schema 2 checks their
  integrity/executability before runtime writes and never silently downgrades.
- Receipt and child analysis use trusted project identity and the startup snapshot.
  Diagnostic commands cannot bypass the configured selection. Packaging remains
  an independent service/script; no build executor or queue belongs to this server.
