# Storage module

## Responsibility

Persist stable Cycle/Build/Run metadata, platform users, hashed Sessions, and user-Cycle submission relations in SQLite; publish verified files atomically, maintain analysis-generation state, project immutable reports, and manage owner-only local tokens.

Android MR cold owners may supply analysis-owned historical coordinates to
`reports.get_mr_evidence` / `android_evidence.load`. Every original full result,
global main-coordinate and source/classification check completes before reducing
the returned raw main index. Kept row dictionaries remain whole; binding and
classification maps stay complete. Default readers and offline consumers omit
coordinates and retain full facts. No Git logic or decode cache belongs to storage.

## Non-responsibility

No HTTP status selection, browser rendering, LLVM/Git analysis, or GitLab network calls.

## Entry files and key types

- `coverage_store.py`: stable `CoverageStore` facade and constructor.
- `cycles.py`, `builds.py`, `runs.py`: resource persistence methods. Run schema 1 optionally supports indexed aggregation in existing metadata_json without migrations or source rows. `profile_format.py` maps only raw/indexed to fixed payload names; `run_aggregation.py` validates bounded sorted exact sources and their inherited outer identity. `create_or_get_cycle_for_user` atomically creates/reuses a Cycle and records the submitter; developer list/detail reads enforce that relation.
- `cycles.py.list_repository_sync_cycles` returns only persisted MR synchronization identities without display projection or a registry lookup. The server worker validates each Cycle separately; a removed project's historical Cycle cannot abort discovery for registered projects. User-facing Cycle reads retain their existing registry and ownership checks.
- `cycles.py.get_current_build_readiness` reads the latest ready Build at the persisted Cycle head and its eligible Run existence in one SQLite statement. It supplies live display readiness without changing generations or resource rows.
- `accounts.py`: AccountStore user/password/session lifecycle. Passwords use salted scrypt; Session rows store only SHA-256 and are revoked atomically on disable/reset.
- `database.py`: connection/transaction context; `schema.py`: schema v9, preserved legacy triggers, account/session/submission tables, and sequential transactional migrations.
- `mr_line_marks.py`: Cycle-scoped mark audit rows, ordered pending observations, and per-Cycle revision checks. `schema_v6.py` adds the three annotation tables without rewriting existing rows. Git runs outside SQLite transactions. Writes and reconciliation commit only if the expected revision still matches.
- `artifact_files.py`: staging, hashing, fsync, atomic paths; `validation.py` and `common.py`: stable field/error rules.
- `integrations/macho_compression.py`: optional bounded system-tool conversion of the selected iOS coverage binary. `CoverageStore.macho_compression` is startup-injected; registration calls it under the existing mutation lock after ordinary UUID validation and before publishing staging. Full bytes/metadata/effective compression/allocation are verified before replacement, with ordinary-file fallback for optimization failures and hard errors for input drift. No Build/Run/schema identity change. Operator policy and rollback: `docs/ios_macho_compression.md`.
  Every returned skip and raised optimization fallback revalidates retained source bytes before publication. The converter's post-tool skip and replacement paths also share its source-drift check. Darwin descriptor-based xattr enumeration/read uses a fixed combined name/value budget; ACL capture has a separate bounded read, with no text-derived attribute sizes or expanded xattr output.
- `analysis_state.py`: `AnalysisStateStore` generation state machine. `CoverageStore` initializes it for every registry on the existing v9 database, and server bootstrap reuses that instance. For both platforms, Run insertion and Build registration with pending promotions request a generation in the same SQLite transaction as the input changes.
- `mr_line_state.py`: stores versioned, content-addressed MR facts by Cycle and source anchor. Atomic, fsynced publication is ordered with mark writes using the SQLite writer boundary. Compact facts carry no per-line Build, Run, or region lists. The cold resolver verifies source and ownership before remapping. Batch read diagnostics emit a bounded reason and digest. A failed directory discovery and an empty directory have distinct cache inputs.
  LLVM batches may use `mr-line-state/2` for effective zero corrections and verified partial hits. Both versions share source anchors and publication discipline. The MR projector owns legacy fallback precedence. [iOS MR line counts](../../docs/ios_mr_llvm_line_counts.md)
- `build_evidence.py`: scheduler-owned atomic pointers to completed independent iOS Build analysis. Its pointer replacement and the Android independent completion-directory rename take the same SQLite writer lock that the mark transaction holds through its final check and commit. Report generation, evidence formats, and cleanup authorization retain their own contracts.
- `reports.py`: `CoverageReportStore` safe latest-success projection.
  Physical output inventory excludes only the result-root completion record;
  nested files with the same name remain ordinary outputs requiring declaration,
  size and SHA-256 validation.
- `android_selection.py`: versioned read-only Android selection. Only verified
  whole-Build duplicates with an earlier exact Run-superset consumer can be
  omitted, preserving first-hit input/export provenance. Unproven results remain.
  Android `reports.get_mr_evidence_references` returns all completion-bound
  discovery inputs for cache identity; selection runs in `get_mr_evidence`, under
  the resolver's existing cold-owner Future and two projection slots. Transient
  proof failures mark internal evidence `selection_retryable` even if loading
  succeeds, while declared missing legacy outputs are non-retryable incomparable
  contracts. Full candidate/keeper validation also calls the reader's
  `verified_lines` against the resolved fixed source index; equal sidecar bytes
  cannot bypass source/module binding. Legacy v1 exclusions remain ignored.
  Offline cleanup calls selection directly and never uses view caches.
- `cumulative_lines.py`: pure cumulative-line format codec. Schema 1 keeps inline region decisions; schema 2 resolves per-line integer `region_ids` against the sibling `mapping-evidence.json`'s `region_mappings` list. Decoded decisions are shared only within one read and are not mutated by report projections.
- `retained_evidence.py`: validates and durably publishes Cycle/Build-scoped compaction evidence tied to immutable single-Build results; existing evidence is re-fsynced before reuse and obsolete proven records are cleanup candidates.
- `tokens.py`: `TokenStore` atomic persistent operator, packaging, run_upload, and GitLab credentials.

## Dependency and data

`storage/analysis_paths.py` owns portable immutable result references relative to the configured `analysis/` root. Reports, replay and cleanup rebind legacy absolute locations only to that fixed local layout and keep their existing identity/physical hash proofs. New references and scheduler state use relative output locations; old bytes/rows are not rewritten. See `docs/paths.md` for compatibility and rollback.

CoverageStore receives immutable `ProjectRegistry` and `XcodeArtifactValidator` collaborators. Build validation resolves Cycle.project to the correct repository and Bundle ID allowlist. It owns one process-local mutation lock; online cleanup takes that same guard only after the analysis worker is paused and idle. Connections are short-lived and never shared across request/worker threads. Runtime files remain below one RuntimePaths root.

Relevant tests live under `tests/storage/`, `tests/server/test_api_contracts.py`, `tests/server/test_automatic_analysis.py`, and analyzer integrity tests.

Runtime cleanup itself is in `ioscoverage.lifecycle.cleanup`; storage exposes retained evidence so idempotent Build/Run replay can distinguish intentional compaction from missing or corrupt files. Cleanup rebinds every incorporated Run to the current read-only SQLite snapshot and requires exact file size/SHA-256 before deleting incorporated raw/indexed profiles or Build artifacts. Source declarations never extend that actual Run input set. Orchestration resolves and validates at most one compatible baseline per selected Build, then compares all missing Runs against that in-memory identity map.

## Android P1

`android_evidence.py.main_source_bindings` owns unique main-tree path/root/module
projection for both independent evidence and formal MR snapshots. `reports.py`
retains the already verified completion descriptors when reading the formal
result, so fallback source bindings and raw export SHA remain available without
depending on a second independent completion or repeating the output hash pass.
Its internal MR snapshot also carries `compiled_exclusions` from the formal
completion's source-classification sidecar, rebound through `verified_lines` to
the exact fixed source index and unique main root/module ownership. Legacy v1
classification remains ignored. This is a read-time projection, not a new
persisted format or a relaxation of missing bound-dependency validation.

`schema_v5.py` transactionally rebuilds platform-sensitive tables while preserving old fields, indexes and triggers; Android Mach-O fields are NULL. `project_platforms` pins historical project identity. Schema initialization migrates the database supplied to CoverageStore; tests must only supply isolated paths. `android_contract.py` owns schema 2 envelopes and pending identity matching; `android_bundle.py` owns bounded artifact/source/compiler/archive binding, using focused binary XML/class/DEX readers. `android_exec.py` checks execution framing without Java. Deep probe semantics use the installed same-Build T10 helper before formal publication. Old iOS canonical JSON is unchanged. Exact production archive fields and trusted-packaging limits: `docs/android_protocol.md`.

Android P1 registration checks actual DEX Offline.getProbes ID/name/count arguments (including interface clinit); intrinsic AGP COPY exclusions remain explicitly indexed via android_agp_policy.py, not a module whitelist. The shared ArtifactFileMixin resumes exact post-rename Build and Run orphans for both platforms. It preserves conflicts and re-fsyncs matched files and directory ancestry before the database write.

Android bundle indexes version 2 add generated-source/task snapshots, nested
Gitlink parent identity, separate compiling/source modules, and exact SMAP source
bindings. `android_smap.py`, `android_smap_lines.py` and
`android_source_mapping.py` are artifact-format validators shared with packaging
and analysis; they never read a client filesystem path. Class/DEX/probe validation
and immutable Build/Run storage remain mandatory. ReportStore separately projects
engine-tagged instruction evidence and full Build source file IDs; it does not
reinterpret Android evidence as LLVM regions. See `docs/android_protocol.md`.

`android_d8_policy.py` owns the locked generated-origin families (ExternalSynthetic,
interface $-CC and initialization -IA). Actual synthetic flags and interface
probe ID/name/count must agree; Java 11 lowered ConstantDynamic accessors still
require exact Offline.getProbes decoding and suitable original class version.
Unknown D8 shapes fail explicitly, without source/module exclusions.

`android_independent_contract.py` owns `android-independent-raw/1` output duties. New-format loading requires canonical input identity, physical completion, graph and completion-declared frozen snapshots. Selection compares raw summaries without a diff, while legacy full pairs retain frozen diff comparison. Formats/policies never substitute implicitly; missing new duties are retryable proof failures. `android_formal_contract.py` owns `android-formal-raw-reference/1`: exact current raw input, physical completion and full export binding. Writers/cleanup validate all raw outputs; report reads validate external completion/input/export alongside formal local outputs. Fallback names the actual raw input/export, never inherited-only counters. Recovery strips formal-only fields before matching exact raw inputs; legacy recovery remains unchanged. Complete raw export SHA and the existing cache/Future/offline proof boundaries are unchanged. See `docs/android_independent_storage.md`.


Versioned Android intermediate policies define which outputs each completion
must declare. Old completions retain their original file validation, and formal
current-independent derivation preserves the exact intermediate policy. See
[consumed intermediates](../../docs/android_consumed_intermediates.md).


`android_formal_contract.py` also owns `android-formal-fixed-reference/1`: the
same exact current-raw physical completion binds the allowed external fixed roles.
New formal forbids local fixed mirrors; direct report/file and cold MR snapshot
reads verify all external fixed SHA/size, snapshot inventory and logical graph
before using its source index. MR-only `get_mr_report_reference` discovers local
completion/input identity and output duties; it defers new fixed-reference
external reads to `get_mr_report_snapshot` under the resolver's existing Future
and two cold slots. Warm views reuse only their frozen contents. This reference
is not a validated formal report or offline proof. Legacy formats retain their
existing checks. No separate validation cache or selection proof runs in the
formal reader. See `docs/android_formal_fixed_storage.md`.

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

An exact completed-object hit may omit private bundle index and snapshot files.
The publisher proves canonical index SHA/size and actual source payloads against
the bound fixed inventory, checks fresh class metadata and revalidates the
pinned completion. Reader formats and persistent role names stay the same.

A03b3 can clone the freshly matched gzip role from a sibling fixed object on
macOS. The new fixed completion still binds an ordinary local gzip and its own
descriptor, with all existing physical and logical read duties. See
`docs/android_fixed_storage.md`.


`android_formal_evidence.py` owns `android-formal-evidence-delta/1`, a strict
whole-Build history overlay over exact current raw. Its logical digest covers the
reconstructed canonical schema-1 formal document plus LF, preserving types and
array order; it never replaces physical raw/completion identity. The formal
contract requires its new complete proof and rejects expanded/overlay mixtures.
Report/file and cold MR snapshots validate it; discovery/hot views retain their
existing ownership. See `docs/android_formal_evidence_storage.md`.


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

`android_formal_evidence.write` is the production streaming writer; `encode`
remains an explicit materializing audit API. The writer validates one complete
row before emitting its changes, writes resolutions without compact wrappers,
then appends canonical metadata/LF, flushes and fsyncs. The coordinate uniqueness
set still scales with raw line count. A partial private file cannot authorize
publication. `android_formal_contract.validate_history` dispatches both supported
delta versions and rechecks every declared history completion/owner/full closure,
including dependencies without a positive proof, before recovery/replay success.


Delta/3 report readers restore fixed rejections from bound inputs and validate
the formal-local, current-raw and fixed completions plus the full logical proof.
Publication, recovery/replay and offline A07 separately validate declared
historical completions and owners through `validate_history`. Expanded legacy
and delta/1/delta/2 retain their own roles and required outputs. Versioned
encoding, dependency validation and rollback are defined in the
[formal evidence contract](../../docs/android_formal_evidence_storage.md#fixed-rejection-role-delta3).


Android MR cold owners may pass a local set of immutable external fixed-graph
proof keys through selection, evidence loading and formal/current-fixed reading.
Every reference edge and full physical SHA/size inventory is still reverified on
every call; only repeated codec exhaustion of identical completely proven bytes
is reused. Every proof rehashes graph/descriptor at the original later graph-read boundary;
first proofs additionally bind the descriptor raw bytes parsed and full gzip bytes
actually consumed by the codec to completion before recording success. Separate
path rehashes alone cannot authorize a reusable proof after replacement/restore. State is confined to one existing Future owner's snapshot invocation;
hot/issued views retain their original freeze, while retry/new key/eviction start
fresh. Direct report/file, publication/replay/history and offline A07 omit this
state and retain complete independent proof responsibilities. Identity, TOCTOU,
consumer table and compatible rollback:
[MR cold validation](../../docs/android_mr_cold_validation.md).

`storage/android_raw.py` owns result-local contributor identity tables and the complete logical raw proof. New `inputs.raw_storage` is explicit; export/completion remain whole physical identities. Evidence, formal/history, replay and offline selection decode all facts before any MR-only residency reduction. See [raw storage](../../docs/android_raw_storage.md).

Complete Android selection validation checks raw format/policy agreement for both
explicit and absent `raw_storage`; physically bound compact bytes without policy
cannot prove a keeper or candidate. Legacy expanded semantic duties remain, while
metadata discovery stays undecoded. See the raw storage and independent cleanup
contracts for the complete validation boundary.

`android-raw-sources/1` extends the result-local raw codec with exact root/path pairs and strict row references, alongside the unchanged contributor-only policy. Full readers and selection prove restored global coordinates and all logical fields before A10 reduction or A07 authorization. Discovery remains undecoded. See [raw storage](../../docs/android_raw_storage.md).

Absent raw policy requires the original string source_root_id/path and integer line on every legacy row, independently of any format/table/reference marker. Full reader and candidate/keeper validation share this boundary; removing the reference itself cannot bypass it. Other legacy facts and extensions, including source_index on a row with complete coordinates, remain unchanged. Discovery stays undecoded.

`android-raw-classes/1` factors only exact typed class four-tuples inside the existing result-local contributor identity table. Each method remains in its identity; the codec restores full ordered identities and all facts before complete logical/global-coordinate validation or A10 reduction. Every new class/index role is proved for readers and stateless candidate/keeper validation. See [raw storage](../../docs/android_raw_storage.md).

`android-raw-occurrences/1` adds strict fixed-position contributor occurrences within the existing class/source/contributor tables. The codec restores every original dictionary before full logical/global-coordinate proof and residency reduction. Reader and stateless candidate/keeper checks share the same policy/role boundary; no cache or lifecycle changes. See [raw storage](../../docs/android_raw_storage.md).

`android_source_projection.py` validates the formal-only source projection against the exact fixed index, summaries and ordered formal rows. The report reader retains instruction rows for the selected root/path during whole-evidence validation and expands its verified source bytes. Publication, recovery and A07 verify the complete projection. See [Build source projection](../../docs/android_build_source_projection.md).

## MCP credentials and inventory

`schema_v7.py` transactionally adds user `mcp_tokens` and its owner/lifecycle index
without rewriting Cycle/Build/Run or evidence. `mcp_tokens.py` owns random one-time
secrets, SHA-only persistence, scopes, expiry, owner/admin metadata and revocation
on request-confined connections. Account disable/reset revokes these credentials
in the same account transaction; reactivation cannot restore them.

`mcp_catalog.py` adds bounded, read-only facade queries. Cycle SQL enforces
submitter visibility and filters before keyset continuation; Build/Run union
queries expose only safe diagnostics including pending unknown-Build receipts.
They never expose manifests, device identity, artifact/profile paths or contents.

`mr_line_marks.py.write` also acknowledges concurrent copies of the exact active
mark by creator/presentation/evidence/head under its existing SQLite writer lock.
Version/generation/publication checks still apply; revision mismatch cannot
permit a different mutation, revoke or revival of an ended annotation.


User MCP Token history is retained and paged in reverse insertion order. SQLite
v8 adds `mcp_tokens_owner_history_index ON mcp_tokens(user_id)`. SQLite appends
rowid to an ordinary secondary index, so personal pages use equality on user_id
and an optional rowid bound to seek only that owner's records in cursor order.
The existing lifecycle index has intervening revoked/expiry keys and cannot serve
that ordering. Admin all-user pages use the table's global rowid order. Both
queries use LIMIT and avoid a history-wide sort. A small personal inventory must
not scan other users' history, including when the selected owner has no records.

`schema_v8.py` publishes only this index and version in one transaction. Existing
Token rows, rowids/cursors, lifecycle data and Cycle/Build/Run evidence are not
rewritten. The HTTP layer signs continuation positions and rechecks owner/admin
scope on every page; safe usernames are joined only for selected owner records.

## Ended MR round ownership

SQLite v9 adds `cycle_rounds`, Build/Run round membership, exact pending repair
exceptions and retirement progress. `storage/cycle_rounds.py` owns cutoff/receipt
ordering and scoped facades. `schema_v9.py` migrates legacy inputs into round one
without inferring closure or rewriting immutable identities. Analysis and mark
state use per-round task UUIDs; old blocked rounds remain distinct after reopening.
Accepted pending Runs reserve the Build ID to their round. Registration rejects
cross-round ownership with `build_round_conflict`; exact repair exceptions select
the original cutoff owner, and promotion filters that round. Analysis snapshots
reject Run/Build ownership mismatches rather than importing or omitting them.
`storage/mr_archive.py` owns self-contained final MR publication and full physical/
semantic cold reads. It follows no old analysis, Git or network dependencies.
Precise registration, replay and rollback contract: [final archives](../../docs/mr_final_archive.md).

Retirement status is a separate verified scope outcome. `retirement_records`
keeps exact candidate/quarantine progress, original input unavailability, bounded
stopped-attempt audit and post-deletion classification. A `/1` all-deleted ledger
is `verification_pending` until the normal service re-inventories actual files.
Only an empty residual set with validated archive/receipt/shared keepers yields
`complete`; failure never rewrites accepted identity or coverage success.
Automatic sweeps reuse this durable result without rescanning completed rounds.
`mr_retirement_claims.py` invalidates a completed shared owner's `_verification`
before a peer journal isolates pending candidates in the same Cycle. Existing
formal/orchestration markers are Cycle-wide, not exhaustive per-object consumer
lists; completed owners with shared retention therefore invalidate conservatively
on same-Cycle release even when their markers appear unrelated. Online maintenance
and reviewed offline apply both commit this update under their existing exclusive
ownership before deletion, so a
restart resumes the affected owner through `verification_pending`. No new table
or process-local completion cache is involved. Explicit audits and archive/receipt
readers retain their independent physical validation duties.
`CoverageStore.reader_gate` is shared across round facades and request consumers;
maintenance drains it before taking the mutation guard.

Temporary upload manifests do not establish a foreign consumer merely by naming
an unregistered Build. The round inventory rebinds other-owner claims to persisted
Build/Cycle membership; residual verification also enumerates physical scratch
entries independently of candidate selection. Unknown surviving bytes cannot
produce complete. Resuming old journals ignores unrelated newer-round evidence
pointers while retaining exact candidate/keeper and shared-consumer proofs.
New journals reject candidate namespace overlap with durable peer claims.
Registered formal/orchestration membership remains round-scoped after closure.
`mr_retirement_claims.py` reconciles a legitimately retired foreign keeper or an
old duplicate candidate only against the peer's exact identity and deleted stage,
absent quarantine, fully validated archive, revision and cutoff receipts; the
small `_peer_deletions` audit survives re-inventory. Missing paths alone never
release a keeper or acknowledge deletion. No schema migration is involved.

Android Run provenance is an optional schema-2 contract validated by
`android_contract.validate_run_aggregation`, using the existing bounded source
validator with an Android-exact field whitelist. APK validation accepts only the
optional exact `android-run-aggregation/1` marker in addition to existing metadata.
Canonical original metadata, real Run rows, pending promotion, generation and
original APK/class/source/exec retention keep their existing semantics; provenance
neither creates source rows nor authorizes deleting them.

## Deployment capabilities

CoverageStore receives a fixed `enabled_platforms` frozenset and an optional iOS
artifact validator. Registry inconsistency rejects before database initialization.
Trusted `project_definition` gates receipt dispatch; iOS registration explicitly
rejects an absent validator rather than substituting success. Android-only injects
no Xcode validator or Mach-O converter. Build/Run schemas, byte proofs, replay and
historical project bindings retain their existing meanings.

## Android scope evidence

`android_source_scope.py` validates bounded fixed Git/component/source identities.
`android_measurability.py` publishes completion-protected contexts and exact
Build/head discovery bindings; cold result readers verify all declared context
dependencies. Startup requires current-policy bindings for live Android Builds
and a verified migration marker. `source_scopes.py` admits model-only evidence
under the existing mutation boundary, rechecking same-head App input membership
before publication. No Build/Run/head/generation mutation occurs.
[Contract](../../docs/android_measurability.md).

Android storage owns the trusted Git and domain-error adapters to the pinned
android_materials wire package. Old and new Builds share one analyzer and
retain their uploaded bytes. Scope lookup keys include the classifier SHA.
See [offline reindexing and recovery](../../docs/android_packaging_cutover.md).

Android Build intake serializes large receipts per store separately from Run writes.
The Android receipt guard precedes the shared mutation guard for publication
and maintenance. Validating uploaded files, Git, ZIP members and producer evidence
does not hold the shared writer guard. Receipt consumes validated indexes once
via a callback with archive-scoped reads. Final publication checks round ownership
again and the insert transaction still promotes only matching pending Runs.
The service retains the existing replay and archived retirement checks.
