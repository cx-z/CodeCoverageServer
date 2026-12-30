# Coverage report workflow

Android schema-2 cold snapshots compute historical MR coordinate bounds inside
the existing Future/two slots. All selected raw inputs still load and validate
completely, in order, before their returned main indexes are reduced. Unbounded
mapping failures retain full rows. Projector bindings, provenance, classifications
and immutable issued views remain unchanged; report/file and offline proofs keep
their complete default representation. See [MR cold validation and raw residency](../../docs/android_mr_cold_validation.md).

Formal single-Build diff/Cycle analysis and both mapped and strict schema-2 MR presentations share the same proven non-executable exclusions. MR classification remains independent of matching Build availability. `mapping/file_classification.py` owns the explicit configuration/resource data policy: plist, JSON, xcconfig, entitlements/privacy, localization, Xcode/dependency metadata, UI/data-model files and common document/image/font/audio/video formats. Binary diffs already have no changed source lines. A resource folder name alone never excludes executable Swift, JavaScript, C++ or Metal source.

`mapping/source_comments.py` scans complete fixed Git blobs and preserves literals as opaque tokens. `mapping/source_non_executable.py` classifies pure comments, whitespace, standalone structural delimiters, imports/compiler directives and proven type/declaration syntax, including multiline signatures and Objective-C declarations. Runtime initializers, default argument expressions, inline bodies, switch branches, immediate closure calls, runtime-sized arrays (including function parameter bounds), C++ object construction, unary cast expressions and mixed declaration/statement lines retain their evidence-based decisions. Objective-C method proof requires a declaration container outside a method/function body; Swift accessor ownership excludes initializer closures and distinguishes explicit accessor lists from implicit getter execution bodies; even a pure local declaration starts implicit getter ownership. Declaration continuation tracks generic return-type delimiters through the complete type boundary and permits a separate accessor-opening brace without transferring ownership to initializer closures. C parameter array bounds are inspected as complete multiline expressions before excluding declaration fragments. Declaration continuation ends at its own signature/body boundary. C line splicing is lexed logically and projected back to original physical row numbers; directive continuation state updates even on blank/comment rows, and the same complete directive-row set is excluded from array-bound scanning. Strict presentation copies apply the same file/line policy and recompute summary/file/detail counts; formal stored reports remain immutable. Unreadable current source is unknown in both presentation paths and requests a retry.

1. **Entry:** `/login/` is the account entry, `/cycles/` is the Session-gated workbench, and `/cycles/<cycle_id>` plus report JSON endpoints remain the report entry. When `anonymous_read` is enabled, the resolver, report, and report-file endpoints used by the browser extension are served without a credential; otherwise they require any valid platform principal. The browser UI uses HttpOnly Session and never stores machine Tokens.
2. **Call chain:** page route -> web shell; Cycle browser -> `GET /api/v1/cycles/<id>/mr-presentation` -> `MergeRequestCoverageResolver.resolve_cycle_presentation` -> existing schema-2 mapping/cache. Formal report APIs still delegate to `CoverageReportStore`.
3. **Persistence:** formal report reads validate completion/file SHA under the fixed latest-success directory. Cycle Web additionally uses the SQLite mark revision and observation cursor.
4. **Background trigger:** repository sync retries pending mark observations. Page refresh can record a newer verified MR version and apply local fixed-source proof.
5. **Success:** latest MR summary and fixed-head changed-line source from an immutable presentation; details require the same Cycle, presentation ID, page version and file ID. Non-MR Cycles retain the formal report view. Formal Build identity and publication time are labeled separately. An identical MR/Build base/start/head diff shows one primary percentage; a different diff additionally labels its formal Build percentage.
6. **Failure:** missing/tampered results are rejected. A valid MR projection may still use prior successful evidence while analysis is pending/failed. Closed/merged MRs remain readable through the resolver when their latest version and complete refs validate; closure alone does not invalidate existing coverage. An unverified version or GitLab/network failure makes the browser independently read the formal `/report` API. A valid formal report remains browsable through `/report/files`, explicitly labeled as a formal Build diff rather than latest MR. The notice states why projection is unavailable; later successful polling restores the current MR view. Missing/corrupt formal results remain errors, and authentication failures never trigger fallback.

The shared `reader_maintenance_busy` response is excluded from formal fallback:
both endpoints wait on the same maintenance barrier. Browser polling preserves
the issued MR summary, partial/marked subsets and file selection while announcing
the temporary delay; a pending bound file response may still complete. Initial
load waits for the next normal poll instead of substituting older Build counts.
If maintenance prevents an expired detail's recovery refresh, that detail ends
loading with a reselection/retry notice; a later successful same-identity poll
does not imply a detail retry. Cleanup is guarded by request and selection IDs
and cannot replace a newer click's pending or completed detail.

The extension POST schema-2 boundary keeps non-strict summary/file descriptors at `measurable:0` with a null percentage, including file details. The Cycle GET summary/details retain their computed ratio. Both use the same immutable presentation and line evidence; output conversion changes only request-owned copies.

The Cycle-only entrypoint also supports `status: diff_only` when an MR has no successful formal report. It still compares the latest diff version's complete refs with the live MR, then runs the existing fixed-Git projector with no Build evidence or published decisions. It reuses the bounded immutable presentation cache and bound detail protocol, with a separate source-only input identity. Readable explicitly non-instrumented paths remain `not_measurable`; other readable lines have no positive evidence and remain `uncovered`; source failures remain unknown. No compiled denominator, percentage, Build or formal report is fabricated. The response keeps `report: null` and reports the existing Cycle `build_count` so the page distinguishes no package from an existing package awaiting a successful report. Pending/failed analysis remains visible. Extension resolver schemas retain their successful-report gate. A later first successful report replaces this source-only view through normal presentation invalidation.

Report `updated_at` comes from the selected successful orchestration’s completion-verified `summary.json` → `completed_at`, not the scheduler’s mutable latest-attempt `completed_at`. Queued, running and failed attempts preserve the prior report’s timestamp and contents; new successful publication advances the report together. This applies to report/file APIs and both MR resolver schemas.

Cycle MR summaries additionally expose `projection.updated_at`, frozen with the issued presentation. It is the latest valid, timezone-aware completion time among the verified formal report and successfully loaded Build evidence, including independent results published without a new formal success. Missing/error evidence and mutable attempt, upload, polling or MR-fetch times cannot advance it. This dates available verified evidence, not a new positive hit or a build of the current head. The Cycle header labels this Coverage evidence updated; the formal report's own time stays alongside its Build identity. Source-only views have no evidence time; non-MR and formal fallbacks label their original Build report time. Extension response fields and formal report timestamps are unchanged.

Cycle summary `analysis.display_status` and the administrative `/analysis` response use `server/analysis_display.py` to distinguish waiting for a current-head Build (`waiting_build`) from waiting for its first eligible Run (`waiting_runs`). Storage selects the latest ready matching Build and Run eligibility in one SQLite read. Registration alone can update this label without a new generation or presentation ID. Only failed attempts with producer-certified `input_readiness` and a known missing-input code can use waiting labels: each engine must first complete its entire independent validation/publication pass. A latest-Run receipt, a null latest Run, or old successful evidence cannot prove that pass succeeded. Genuine execution errors, unknown/legacy `build_selection` outcomes, idle, succeeded, queued and running states retain their labels. The reader never rewrites durable state, errors or formal latest success, and never scans LLVM/JaCoCo evidence to infer the attempt outcome. Extension responses keep their existing status contract.

An export containing compiler code regions but no project mapping fails analysis before publication. Genuine unmeasured compiler lines retain `not_measurable` semantics. Report and report-file APIs validate immutable latest-success output without comparing it with live MR refs. The Cycle page instead uses the latest registered MR diff projection, without changing these formal endpoints or their denominator. The server reads the latest diff ID and compares its complete refs with the live MR before issuing the shared immutable presentation. Source text in mapped details comes from that fixed target head; the extension still verifies its own page-selected version and DOM row refs. Polling keys off presentation identity, so MR or independent-evidence changes update the page even with an unchanged formal generation. Late file responses cannot overwrite a newer selection or snapshot; expired snapshots trigger resolution again and retry the requested file once, even when a restart recreates the same presentation ID. Concurrent recovery joins the active refresh promise; a newer click supersedes that recovery. Admin analysis request/start/completion timestamps remain separate from the immutable report publication time.

The read-only MR resolver supports two explicit protocols. Schema 1 preserves the three-Build-ref equality gate and returns `stale_diff` on mismatch. Schema 2 requires the page-selected numeric `page_version` (GitLab diff ID), verifies it through the registered MR's latest diff-version metadata and compares all three refs with the live MR. It then returns a separate presentation bound to Cycle, target base/start/head, page version, report generation, current Build, orchestration and input-set hashes. A page that still calls its old version “latest” is rejected. The resolver never creates a Cycle, advances its head, schedules LLVM, or modifies a report.

Schema 2 evaluates completion-verified formal line facts, applicable incorporated and independent Build exports, and compact state against the fixed Git target for both matching and differing refs. Exact refs qualify for strict transport only when the resulting row classifications and summary agree with the formal report and the existing independent-evidence transport rule permits it. `analysis/mr_presentation.py` reads the current fixed Git diff and independently normalized, completion-bound single-Build exports referenced by the successful orchestration plus independently published Build references from `analysis/build-evidence/<cycle>/<build>.json`. The latter are published by the background orchestrator even when no analyzable current Build exists, and do not advance formal latest success. References already incorporated into the formal Run set are ignored. A Build with no successful result supplies no evidence. Each Build is mapped directly to current code through exact paths/one-to-one rename, Git unchanged hunks, exact line content and an ambiguity veto (`mapping/mr_lines.py`). No whole-region invalidation is used for this display-only path. A full same-Build line hit or an already complete, completion-verified published line decision (including mixed historical region evidence) wins over other missing/unhit evidence. For competing complete hits, the projection prefers verified direct evidence from the selected Build at the current MR head and displays `current_build`. A direct LLVM hit from a previous source snapshot is labeled `historical_inheritance` after remapping. Verified current code without applicable complete or partial coverage is uncovered, including when historical candidates are ambiguous. Unknown is reserved for unverified current source or coordinates. Historical gray classifications apply only to mapped unchanged lines. A validated LLVM export with no instrumented region at a uniquely mapped Build coordinate preserves the existing non-measurable classification, including files outside the instrumented target. Different profiles remain independent.

For iOS, effective LLVM file-segment counts can prove an entire measured row missed, even when an enclosing region has a positive count. The shared projector suppresses formal hits from the same verified Build/input and legacy compact partials at the recomputed source coordinate. Other applicable hits remain independent. A compact-only legacy partial with no recomputation proof keeps its old classification. [iOS MR line counts](../../docs/ios_mr_llvm_line_counts.md)

MR presentations are immutable derived in-memory snapshots. The shared cold owner also verifies and publishes compact source-anchored facts in `analysis/mr-line-state/<cycle>/<digest>.json` under the existing report and independent evidence verification boundary. Logical inputs include independent Build reference identities even when the formal report generation is unchanged. The resolver owns an eight-entry cache protected by a lock, with at most two cold projections at a time; disk/network/Git work runs outside the cache lock. A per-input Future gives one computation owner; waiters do not hold the cache lock. Issued IDs also hash the actual complete snapshot contents, so a summary and all details under an ID remain immutable. Transient data failures are retried after 15 seconds; a successful compact-directory discovery immediately bypasses any degraded discovery cache entry. Unsupported compact policies generate diagnostics and are skipped without a timed retry. Changed recovered contents receive a new ID while the old ID retains its original details until eviction. Genuine immutable mapping ambiguities do not trigger these retries. File reads require the issued presentation ID, page version and exact server file ID in the same registered project/MR. Eviction/restart returns `presentation_expired` and requires re-resolution. Counts cover the complete current MR new side, not loaded DOM rows. Mapped projections with a successful formal report compute `measurable = covered + uncovered` and `changed_line_coverage_percent = covered / measurable * 100`, for both the whole current MR and each file. `not_measurable`, `unknown` and deleted lines are excluded; a zero denominator returns null. This is a display-state ratio, not the old Build compiled denominator, and it remains available after MR commits change or independent evidence arrives. The source-only `diff_only` view keeps `measurable: 0` and a null percentage until a first successful report exists. Background pending/failed status remains visible while valid evidence is annotatable. Source Build, commit, input/export identities accompany positive evidence; the resolver report reference retains the published report time.

The extension verifies the active version link before/after requests, and verifies each actual row's structured comment `data-position` (three refs, exact new path, new line) before applying schema-2 markers. Unverified rows receive no marker. Route, page version, presentation and controller/file revision invalidate late work. Its viewport scheduler remains limited to four file requests with incremental file discovery and 200-marker batches. Metadata polls detect report/MR updates even if generation is unchanged.

The Web layer never receives arbitrary filesystem paths and browser text uses safe DOM projection. Tests: `tests/web/test_report_ui.py`, `tests/server/test_gitlab_coverage_resolver.py`. Guide: `docs/coverage_report_ui.md`.

`storage/cumulative_lines.py` reads two cumulative-line disk formats. Legacy schema 1 contains inline `lines[].regions` (older minimal documents without a schema field are also treated as inline). Schema 2 contains `lines[].region_ids`, zero-based integer indices into the same completed directory's `mapping-evidence.json` → `region_mappings` list. That existing, deterministically sorted table stores each full region decision and its historical attempts once; no second evidence table is embedded in the line document. New-format indices must be integers (not booleans), in bounds and refer to the exact line's repository path; inline/reference mixtures and unknown schemas are rejected. Decoding restores the previous in-memory line shape using read-local shared region dictionaries. Public report/file schema 1 and MR resolver schemas remain unchanged, as do all counts, coverage sources and stored decisions. No old result is rewritten or migrated in place.

Report JSON reads remain size-bounded: ordinary metadata and independent LLVM exports use a 128 MiB limit. `cumulative-line-coverage.json` retains its separate 512 MiB limit for large legacy inline reports; the required schema-2 `mapping-evidence.json` has a dedicated budget of the same size so extracting inline decisions into a shared table does not subject them to the smaller metadata limit. Each file is bounded independently. Summary, file details and strict MR snapshots share the decoder after completion output-set, size and SHA-256 verification, including the referenced mapping table. New analysis versions create fresh immutable results; ordinary reads continue serving old reports without requiring reanalysis. The real-publisher capacity regression is covered in `tests/analysis/test_cycle_coverage.py`; table-boundary and ordinary-metadata limits are covered in `tests/web/test_report_ui.py`.

Large-file mapping first proves complete earliest/latest subsequence embeddings or uses a bounded edit-distance band; repeated text alone cannot invalidate a uniquely ordered unchanged block. If both alignment budgets are exhausted, no unproven Git candidate inherits coverage: ambiguous and novel current measurable rows remain uncovered unless a different verifiable source supplies a stronger decision. Text uniqueness alone does not prove forced identity across optimal alignments. Rename ambiguity is checked only against actual competing removed/added identities using fixed, literal-path Git comparisons, so an unrelated added file does not invalidate a rename.

Android adds an explicit JaCoCo independent-line adapter to this
same MR projection/cache path. Exact refs also merge history. Original instruction
counters remain available separately from formal compiler-proven inheritance;
only raw complete same-Build lines become MR historical candidates. Web exposes
root-isolated complete Build source separately from MR changed files and labels
Android/JaCoCo, variant, strict instruction semantics and partial red. Extension
metadata is optional, keeping prior iOS consumers and non-strict category-only
statistics. P3 isolated acceptance and later target-device/P4 boundaries are recorded in the task status.

Extension resolver HTTP responses keep the legacy exact-key JSON report reference.
Optional `X-Coverage-Engine` and `X-Coverage-Variant` headers label Android in new
clients; old clients ignore them. Full formal report/Cycle Web metadata remains
optional JSON. The shared projection may be non-strict even with exact refs when
formal/compiler and historical-line classifications differ; extension category-only
statistics are preserved while Cycle Web computes its independent MR ratio.

Android strict classification requires matching refs, summary totals and the complete
`(repo_relative_path, new_line_number) -> state` map. Equal totals cannot authorize
strict mode when rows differ; duplicate coordinates also reject strict mode. The
comparison reuses the same completion-verified formal snapshot supplied to the
projector and runs outside the shared cache lock. Classification changes advance
the MR cache identity without rewriting issued snapshots or stored results.

Valid complete historical hits still win. Otherwise verified current Android
instruction counters (including partial red and zero hits), from independent or
completion-verified formal evidence, take precedence over an unrelated historical
read/mapping failure. Historical failures cannot remove those current rows from the
MR denominator. This priority does not authorize unresolved coordinates, root/module
mismatches or historical-only negative evidence as current measurements.

Android formal snapshots also carry the main-tree path/root/module bindings from
their completion-verified `source-index.json`. These bindings remain authoritative
when current independent evidence is unreadable; a current-head formal index
missing a path cannot authorize arbitrary historical ownership. Main-tree path
duplicates are rejected. Formal raw-complete green fallback carries the selected
Build identity and complete raw export SHA. Legacy formal uses its own input
identity/local raw; `android-formal-raw-reference/1` verifies its bound external
raw completion/inputs/export and exposes that actual independent input identity, preserving the extension's existing evidence checks. Partial/inherited-only
formal counters do not become raw complete historical hits. The same validated
read supplies bindings, line states and evidence identity without a second output
hash scan.

Android discovery retains every completion-bound candidate in the presentation
input key, including later duplicates. Only on a cache miss/retry does
`reports.get_mr_evidence` call `storage/android_selection.py`, inside the existing
per-input Future and two cold projection slots. Thus hot views skip full selection
hashes, concurrent callers share the proof, and eviction also discards its reuse.
Only a verified later exact duplicate with equal whole-Build facts and an earlier
exact Run-superset consumer can be omitted. First-hit input/export SHA and
future-head semantics remain unchanged.

Transient proof errors retain candidates and mark the projection retryable even
if fallback loading succeeds. The existing 15-second retry preserves issued
details and publishes a new ID if recovered contents change. A declared legacy
contract lacking required sidecars is incomparable, not itself a transient read
failure; it stays discoverable without expiring an otherwise healthy view. New,
changed or removed completion references invalidate through discovery identity.
An issued presentation ID binds the input key and snapshot contents, so removing
a redundant discovery reference changes the ID even when the projected lines match.
Healthy cached views remain frozen in memory and do not continuously rehash
immutable output bodies; out-of-contract in-place disk damage is detected on the
next cold computation, input change or eviction, not by every warm poll.

The offline independent cleaner invokes fresh selection, original-input binding
and full candidate/keeper validation independently. No online cache or issued
presentation can authorize deletion. Formal history identities are not rewritten.

`android-independent-raw/1` supplies the same canonical raw, ownership, classification and actual `completed_at` to MR projection without materializing independent full-source/diff/formal copies. Formal reports and their full-source API remain complete. Full evidence SHA semantics, Future/cache ownership, retry and issued snapshot immutability are unchanged. See `docs/android_independent_storage.md`.

New formal raw-reference readers verify external raw plus formal-local fixed data,
without running full independent/selection scans outside the cold owner. Damage
to independent-only fixed copies may use formal fallback; loss/corruption of the
bound external completion/input/raw rejects the formal result. Published markers
are never repaired in place. Contract and recovery: `docs/android_independent_storage.md`.

Android formal fallback preserves raw-complete greens, measured reds and compiler
gray from the completion-bound formal classification sidecar. `verified_lines`
rebinds it to the exact fixed source index and unique main root/module ownership;
only the current Build with identical complete source bytes may use it, and
measured instructions veto gray. Legacy v1 exclusions remain ignored. Missing
bound external raw/fixed data still rejects the formal read. The MR snapshot
behavior uses `mr-lines/21`, retaining the existing Future/two-slot cold owner,
retry and frozen issued views; no persisted analysis format changes.

Formal generation parses completion-verified Android canonical raw with the same
capacity as independent evidence loading. The 128 MiB ordinary report-metadata
bound does not apply to that raw file; metadata limits and physical raw SHA/size
verification remain unchanged.


Android readers verify the published version's declared output set and follow
the exact formal current-raw and historical dependencies. See
[consumed intermediates](../../docs/android_consumed_intermediates.md).


With `android-formal-fixed-reference/1`, formal fallback obtains source bindings
from its exact current-raw independent index after validating all external fixed
roles and logical graph. Schema-2 discovery reads only a locally verified formal
identity via `get_mr_report_reference`; external fixed-reference validation occurs
in `get_mr_report_snapshot` inside the existing per-input Future and two cold slots.
Warm refreshes reuse frozen snapshots; cold input changes, eviction and timed
projection retries revalidate. Direct report/file APIs and schema 1 still validate
on every read; discovery is never an offline proof. Missing/corrupt bound fixed
data rejects those validated reads even when materialized full-source details
exist, without rewriting already issued MR contents. Unavailable online independent
candidate discovery still permits formal fallback when that physical dependency
is intact. Raw export/provenance, exact-source classification gates and issued snapshots
retain their existing meanings. Legacy raw-reference formal keeps local fixed
copies. See `docs/android_formal_fixed_storage.md`.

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


New formal `android-formal-evidence-delta/1` keeps materialized diff and complete
source APIs. Direct report/file and cold MR snapshots validate its full logical
proof over exact raw/fixed dependencies, without rerunning historical decisions.
MR identity discovery adds no overlay/raw decode; the existing Future/two cold
slots own validation, and hot/issued views stay frozen. Raw-complete provenance
and missing-bound-dependency rejection retain their existing semantics. Validated
reads add parsing/hash costs. See `docs/android_formal_evidence_storage.md`.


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

Raw table inputs decode complete ordered contributors and all additional raw fields before formal proof or A10 residency reduction. Discovery stays undecoded; Future/two-slot, warm/issued freeze and complete physical export provenance remain unchanged. Default complete readers retain all facts. See [raw storage](../../docs/android_raw_storage.md).

Android source-table raw is fully restored and globally validated through the existing raw codec before MR residency reduction or formal evidence decoding. Existing discovery/Future/two-slot/frozen-view and missed-contributor positional contracts remain unchanged. See [raw storage](../../docs/android_raw_storage.md).

`android-raw-classes/1` restores complete contributor identities/methods and ordered occurrence facts before any report, formal delta or MR residency projection. Raw-complete export provenance remains the entire physical file; discovery/hot/issued ownership and full-source API duties do not change. See [raw storage](../../docs/android_raw_storage.md).

`android-raw-occurrences/1` restores complete contributor dictionaries and missed positions before formal/MR consumers. Whole physical export provenance, complete source APIs, full cold validation, undecoded discovery and frozen hot/issued ownership remain unchanged. See [raw storage](../../docs/android_raw_storage.md).

Android formal full-source detail uses the frozen [Build source projection](../../docs/android_build_source_projection.md) when declared in inputs. The report store expands one file after whole formal/raw/fixed validation. Legacy formal results keep the materialized reader. MR issued snapshots and the Web/extension request identities retain their existing contracts.

Cycle Web layers Marked Unreachable over the shared immutable evidence snapshot. Strict iOS marks require a matching fixed source row and measured formal regions with zero hits. Mapped marks require applicable, unchanged-line evidence of measurement and no complete or partial hit. Android uses verified instruction counters and applicable historical evidence. `mr_mark_presentation.py` derives the marked subset for rows, files and MR summary from that overlay. Its ID binds the shared evidence and SQLite revision. A confirmed edit/deletion permanently invalidates the old mark. A verified unchanged line can move across coordinates and one-to-one renames. Extension and formal report endpoints retain their own shapes and quantities.

The Cycle MR overlay also counts uncovered rows with applicable hit evidence as `summary.partially_covered`. It uses the same strict or mapped row evidence as mark eligibility. The count belongs to the issued Cycle snapshot and is included in its uncovered total.

Cycle mark overlays have a separate eight-entry cache from base MR projections. A mark revision can expire an older overlay without evicting the underlying base projection. Strict native evidence checks run on the Cycle projection key. Extension-only strict reads use their regular source classification. The Cycle overlay identity includes the independent publication references observed during projection. The write transaction rechecks those references, the cached base identity, the formal success generation, and the mark revision before commit. A queued generation can coexist with mark or revoke operations while the MR version, mark revision and published evidence still match. Mark writes advance only their own revision. Publication of a new formal success or a change to a bound independent Build reference expires the previous presentation for writes. Subsequent partial or full hits hide the badge when the Cycle view refreshes. The independent reference check reads publication metadata and skips full report and export bodies. Independent iOS pointer replacement and Android completion-directory rename take the same runtime SQLite writer lock as the mark transaction. Validation and preparation stay outside the publication lock. If publication becomes visible first, the write rechecks the new references and rejects the old view. If the mark holds the writer lock first, publication waits until its transaction ends.


MCP reads use the same Cycle presentation and separate formal report semantics,
with an additional live presentation comparison before paged file/line reads.
`cycle_presentation_files` computes file partial subsets from issued immutable
rows without copying source bodies. Web/MCP row writes share the permission and
payload service, then the existing resolver/store. Exact concurrent active-mark
replays acknowledge their UUID without changing stale data. MCP never schedules
analysis or changes formal quantities. Client contract: `docs/mcp.md`.

MCP file metadata and paged detail share `_cycle_file_descriptor` for partial
subsets. `cycle_presentation_file_page` validates Cycle/page/file identity and
projects only selected row evidence under record/byte limits, retaining the full
immutable snapshot for counts. Web and extension full-detail contracts remain
unchanged. A post-commit refresh failure cannot turn an annotation receipt into
a retryable failed mutation.

## Final archived MR branch

`server/mr_finalization.py` invokes a fresh existing resolver/projector only after
accepted execution drains. Stopped unprocessable input and unresolved annotation
cursors receive terminal audit. A verified final projection preserves existing
row semantics; unverifiable coverage uses complete fixed-diff/source unknown rows
and null percentage with an explicit unavailable outcome. Complete
source/rows/marks are published and fully read back before SQLite switches to
archived. `server/mr_archive_reader.py` supplies Cycle/MCP cold reads, history
round links and extension adaptation. Formal report/file and Android full-source
reads return explicit `report_retired`; archive errors do not authorize fallback.
Extension still verifies the live latest version and row three-ref identities.
Archive views do not issue annotation writes. [Contract](../../docs/mr_final_archive.md).

Archive notices and MCP summaries expose actual `retirement_status` and final
outcome; archived alone does not imply input deletion. Authorized HTTP coverage handlers hold a shared reader lease through their
response; MCP holds it while materializing authenticated tool results, so automatic retirement waits
for old formal/file/tool readers before releasing their dependencies.

Archived extension summary/detail reads verify the remote MR is still ended and
its latest diff version still equals the archive, before the periodic observer
has necessarily updated local round state. Reopening/version drift fails closed.
Previously issued live file identities expire on local archival; Cycle details
must also present the archive's identity and cannot receive a summary in place
of a stale file response.

The optional memory side channel observes cold owners, slot waits, evidence/projection/serialization and cache publication, while distinguishing hot hits and shared-Future waits. These are intervals on the shared main-process curve, never independent per-request RSS. It preserves the existing Future/two-slot/cache owners. See [memory](../modules/memory.md).

Android file-level reasons now come from the common measurability classifier:
file_rule, component_model or project_declaration proofs remain distinct from
compiler exclusions. Scope/config/program changes issue new result and MR
identities; issued snapshots remain frozen. Current Build compiler exclusions
retain exact-source gates, measured/partial rows veto gray, and missing-hit
behavior is unchanged. [Classification](../../docs/android_measurability.md).
