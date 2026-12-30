# Analysis module

## Responsibility

Validate immutable registered inputs, run fixed Xcode 26.3 LLVM commands per Build, map the current Build to its fixed Git diff, conservatively accumulate unchanged historical regions, publish content-addressed evidence, and orchestrate all valid inputs for a Cycle.

Optional iOS coverage-binary filesystem compression is owned by registration/offline maintenance, not analysis. LLVM and integrity readers continue normal file reads of identical bytes; no decompression cache, concurrency increase, input identity or analyzer-version change is needed. See `docs/ios_macho_compression.md`.

For Android MR residency, `mr_presentation.android_raw_coordinates` computes an
owner-local historical-coordinate superset through the existing complete-source,
rename and ambiguity mapping. Failed mappings retain full raw for that Build.
The ordinary projector still owns all evidence/source gates and four-state
priority; storage receives only opaque coordinates after analysis planning.
See [MR cold validation](../../docs/android_mr_cold_validation.md).

## Non-responsibility

No HTTP parsing, Run upload, schema migration, Token handling, Git checkout/worktree mutation, GitLab API, browser rendering, or cross-Build profile merge.

## Entry files and key types

Within a Git hunk, every leading plus/minus is a payload marker, including
embedded patch headers in documentation. File headers are handled before hunks;
exact old/new hunk lengths and unsupported body framing remain strict. Parsing
precedes classification; documentation still stays outside measurable coverage.

- `single_build/analyzer.py`: `SingleBuildAnalyzer`, `AnalysisConfiguration`.
- Fixed Git diff arguments come from `integrations/git_repository.fixed_diff_arguments`. `diff/analyzer.py._generate_git_diff` and `cumulative/analyzer.py._git_diff` select Git defaults and execute through their existing audited runners. Current and historical Cycle comparisons retain separate labels and raw patches. Normalized diff documents continue to determine semantic identities. Android formal `_diff` and MR/mark `mapping/mr_file_identity.fixed_diff` use `GitRepository.diff_text()` with explicit Myers and `--no-indent-heuristic`. Each entry retains its own hunk coordinates and coverage rules.
- `diff/analyzer.py`: `SingleBuildDiffAnalyzer`; `diff/git_diff_parser.py`: NUL status and zero-context patch parsing. Both diff and cumulative analysis apply the shared `file_classification.is_non_instrumented_file` and `source_non_executable.non_executable_lines` rules to complete fixed-head blobs before compiler-region decisions. Proven exclusions have empty region evidence and never enter summary/file denominators; executable hit/inheritance rules are unchanged. Exclusion changes version diff, cumulative and orchestration identities together; old results require reanalysis rather than in-place mutation.
- `cumulative/analyzer.py`: `CycleCoverageAnalyzer` and historical hit selection. Calculation and summary counting still use full in-memory region decisions. Only publication passes lines through `storage/cumulative_lines.py`: cumulative-line schema 2 replaces inline decisions with indices into the already unique, deterministically sorted `mapping-evidence.json` region table. Evidence is stored once across those two files; mapping evidence, summaries, manifests and completion markers retain schema 1. Cumulative and orchestration analyzer versions participate in input identities, so the new representation publishes to a new immutable directory rather than rewriting a prior result. Report reading supports both line schemas; fixed denominators, inheritance and profile handling are unchanged.
- `mapping/coverage_export.py`: llvm-cov region normalization. For MR reads it also exposes the existing per-file segments. `mapping/llvm_line_counts.py` checks effective counts against fixed source at mapped changed-row coordinates. It excludes gap and uncounted spans and lets an explicit zero count correct an enclosing region hit. Formal analyzers keep their existing region rules. [iOS MR line counts](../../docs/ios_mr_llvm_line_counts.md)
- The shared explicit configuration-name policy includes Gradle build/settings scripts (Groovy/Kotlin DSL) and Gradle/wrapper properties, outside the APK/native runtime scope. It does not exclude arbitrary `.gradle`/`.kts` source or a directory by name. Changing this shared exclusion advances diff/Cycle/orchestration and MR identities; existing results remain immutable.
- `mapping/jvm_source_non_executable.py`: Java/Kotlin-only trivia and complete package/import proof, shared by Android formal diff, full Build sources and both MR projection paths. It owns request-local nested comment/string/template frames, keeps literal payload eligible, and conservatively declines Java Unicode-escape files. Its narrow expression-free declaration/delimiter candidates authorize nothing alone. `android/source_classification.py` owns the completion-bound sidecar: exact source/root/module identities, streamed original line inventory and actual JaCoCo method counters must prove classification complete; missing positive-method line tables or excluded/unresolved classes veto compiled exclusions. Measured evidence wins, including partial red. MR compiled gray requires the selected current Build and exact whole source, never historical text-only inheritance. Android engine identities include classifier sources; MR cache is versioned separately. Native declaration classification continues to use its own lexer.
- `mapping/source_region.py`: exact Git line/range inheritance evidence for formal reports.
- `mapping/jvm_source_non_executable.py.declared_package`: build-tool lexical package ownership over frozen compiler inputs; directory names never override declarations. Java ownership first performs JLS 3.3 Unicode translation (eligible backslashes, repeated `u`, non-recursive results), then lexes logical CR/LF lines. Malformed eligible escapes supply no ownership proof. This translated input is confined to package ownership: physical-line exclusions and compiler classification still reject original Java escape-bearing files, preserving their original coordinates. Other unsupported or ambiguous declarations supply no ownership proof.
- `mr_presentation.py`, `mapping/mr_lines.py`: read-only current-MR display mapping, separate from formal region inheritance. It resolves full, partial and measured-zero facts from both engines and verified compact state using the same fixed-Git mapping. Historical uncertainty cannot veto a valid fact or turn a verified current measurable row into Unknown. Its MR/file summaries compute the display ratio `covered / (covered + uncovered)`, excluding unknown and non-measurable lines; zero denominators return null. The Cycle-only no-report view calls the same projector with an empty evidence set for source/diff rendering without a percentage, compiled denominator or positive hit. See `workflows/coverage_report.md`.
- `mapping/source_comments.py`: one fixed-source lexer with physical-line projection. C phase-two backslash/newline splicing precedes token recognition; numeric tokens protect C++ digit separators and raw literal payload cannot acquire a closing delimiter from a splice. Incremental expression context consumes Swift operators using the language-reference Unicode head/continuation ranges and dot-operator grammar, including comment-separated whitespace and try/await prefixes, without rescanning physical-line prefixes. Extended regex literals retain regex backslash escaping independently of delimiter hashes; raw strings retain their separate escaping rules. `mapping/source_non_executable.py` requires a complete declaration row, owns selector/accessor/continuation context, and distinguishes type definitions from C++ object construction. VLA bounds, mixed declaration/statements, unary casts, initializer closures and executable defaults remain eligible. C code rows participating in line splicing retain evidence-based decisions unless comment, blank or directive proof applies; a physical declaration fragment cannot prove the joined expression non-executable. Multiline selectors, associated-value types, balanced generic return types and enum raw literal spellings are supported. C array-bound expressions are checked across physical rows before declaration continuation proof. A Swift property may own its next-line accessor brace only without an initializer. The property body chooses an explicit accessor list or an implicit getter at its first body content; once execution starts it cannot regain accessor-list ownership. Preprocessor directive rows, including all physical continuations, are shared between the C array prepass and declaration classifier, so macro replacement brackets never own later C syntax. Formal diff/Cycle analysis and both mapped and strict MR snapshots use these exclusions; source-only projections preserve the same decisions without fabricating a percentage.
- `mapping/file_classification.py`: shared formal-report and MR data classification for documents, project/dependency metadata, plist/JSON/xcconfig/privacy/entitlement configuration, localization, interface/data-model resources and common image/font/audio/video/data formats. Model `contents` is recognized only inside `.xcdatamodel`/`.xcmappingmodel`; executable files are not excluded by a Resources/bundle/catalog directory name. The code owns the complete case-insensitive suffix and exact-name lists. Unknown types still require existing coverage evidence.
- `orchestrator.py`: `CycleAnalysisOrchestrator` snapshot selection and stage coordination; missing/untested-current selection also refreshes independent Build evidence without publishing a formal Cycle success. It attempts all eligible LLVM Builds, records each outcome, and propagates independent execution failures. Both engines emit `input_readiness` only after their complete independent validation/publication pass succeeds; the display layer may then label a missing current package/Run as waiting.
- `scheduler.py`: single generation worker and shutdown coordination.
- `process_orchestrator.py` / `process_worker.py`: production-only, terminable process-group boundary around the unchanged Cycle orchestrator.
- `command_runner.py`: argv-only subprocess evidence.
- `storage/retained_evidence.py`: verified same-Build merged-profile baseline used after raw profile compaction.

## Dependency direction and data

iOS orchestration and Android publication write downstream `output_directory` relative to `analysis/`, using `storage/analysis_paths.py`. Replay accepts legacy locations through the same fixed-root binding before full completion validation. Android helper source selection defaults to `../android_sdk` relative to the server repository and supports `COVERAGE_ANDROID_SDK_ROOT`; Java/helper config paths also use the server repository. See `docs/paths.md`.

The orchestrator calls the three analyzers; analyzers share mapping/parser utilities and fixed integration boundaries. They read SQLite snapshots and immutable files and publish only under root runtime `analysis/`. No analyzer reads mutable working-tree source. The HTTP service executes each orchestration attempt in one child process group; its LLVM and Git descendants inherit that group. The process adapter keeps ownership until every member has exited, including when the Python leader fails first, and applies bounded TERM then KILL cleanup. If termination cannot be confirmed, the scheduler and durable generation remain running, cleanup stays blocked, and no replacement analysis may overwrite ownership of the unresolved group. The failure transition occurs only after absence is proven, so a post-commit persistence exception cannot open the cleanup barrier early. The worker and every controlled subprocess also inherit the parent's `server.lock` lease; an abrupt parent exit therefore leaves runtime ownership attached to the surviving analysis execution. Diagnostic CLIs continue to call the same orchestrator directly while holding the runtime process lock.

A permission-denied signal-0 probe is not proof that a process group has exited. The adapter conservatively treats it as active and continues the existing bounded exit wait; only a process-not-found result proves absence. Persistent denial retains execution ownership and cleanup blocking under the existing termination-failure path.

After cleanup, `SingleBuildAnalyzer` treats incorporated Runs as one Cycle/Build-scoped validated baseline and merges it only with new profiles from that same Build. Diff and cumulative input validation accept a missing non-coverage artifact only when completion-protected retained evidence authorizes that exact Build role; the selected coverage binary remains mandatory. The input-set identity still contains every Run identity, and the cumulative analyzer continues to consume one independent export per Build. Input orchestration resolves that retained baseline once per Build, avoiding repeated hashes of large immutable exports for each missing raw profile.

LLVM compiler paths are mapped within the Server analysis layer. New Debug packages use normalized repository-relative coverage names, checked by exact membership in the Build's fixed Git tree and validated against fixed source blobs. They never resolve against the server working directory or select a compiler root; dot/traversal components, empty components, and backslash aliases are rejected. Canonical absolute paths from legacy packages retain filesystem resolution, including local symlink aliases. Foreign absolute compiler roots are authorized only through the project's immutable `compiler_repository_names` directory-name allowlist, defaulting to the registered repository basename. With the Build's fixed `git_sha` tree and source loader, the analyzer finds one unique allowlisted directory boundary whose remaining full relative path exists in that tree. It then reuses that directory-boundary prefix for the remaining compiler paths instead of comparing each filename against all Git paths. Exceptional paths cannot introduce a second valid root; a one-time index of nested allowlisted splits in Git paths preserves ambiguity rejection even after prefix reuse. Multiple valid splits or roots fail with `coverage_path_mapping_ambiguous`. Unregistered roots are not inferred. Generated/external files without a fixed Git path remain unmapped. Each normalization owns its prefix and indexes locally; no cross-Build or shared mutable cache is introduced.

Cross-Build function comparison preserves the complete symbol and normalizes only a source-file qualifier tied to the mapped full relative path (or the existing Clang basename qualifier). Swift can retain an absolute source qualifier even after coverage filename prefix mapping. Different symbols or qualifiers for a different source path do not inherit hits. Region ranges, fixed source bytes, and Git line mapping still must match.

LLVM macro expansion records (kind 1) link invocation sites to expanded regions. Normalization skips these records, as it does skipped and gap regions, and uses ordinary code regions for changed-line hit evidence. Unrecognized region kinds still mark the mapped file as unknown.

Mapped regions and segments retain their fixed Git blob coordinate checks. If measurable code regions or file segments exist but no repository code region maps, analysis fails with `coverage_path_mapping_failed` rather than publishing an all-`not_measurable` report. `coverage_path_source_mismatch` remains a safe failure code. Normalized evidence uses repository-relative filename fields and records unmapped files only as a count. Internal region `function_name` values preserve LLVM's raw function identities and may still contain absolute source qualifiers; function comparison handles those qualifiers without rewriting the stored identity. Public report region projections exclude function names. Both diff and cumulative analysis receive the allowlist through `AnalysisConfiguration` from the same startup-fixed ProjectRegistry snapshot; production workers receive it in the private registry transport. The policy participates in orchestration, diff, and cumulative identities, and mapping changes bump all three versions so retry cannot reuse an old complete report before revalidation. Build/Run identity and persistence are unchanged.

The foreign-root policy relies on a trusted packaging workflow: the credential holder uses `coveragectl` on the intended project, keeps its worktree clean and Git SHA frozen from prepare through register, and archives that checkout. The Server verifies the declared commit in the registered repository and the uploaded artifact identities, but cannot independently prove from the LLVM export that the Archive was compiled from the exact Git blob bytes. A deliberately or accidentally mismatched Archive with matching repository-relative source paths can pass geometric checks. This is the explicit trust limit of existing Build metadata; it is not a source-content attestation.

Tests are under `tests/analysis/`, with scheduler integration under `tests/server/test_automatic_analysis.py`.

Run payload lookup is shared through `storage.profile_format`: raw uses `payload.profraw`, indexed uses `payload.profdata`. Orchestrator preflight and SingleBuildAnalyzer validate each actual Run and pass same-Build raw/indexed inputs plus a compatible retained baseline to the existing LLVM merge. Input identities still bind metadata SHA (including aggregation), payload SHA/size and actual Run IDs. Provenance overlap is allowed; no source dedupe, cross-Build merge, denominator or historical inheritance change is introduced.

Legacy summary/category names such as `profraw_count` continue to count actual Run input objects, including indexed objects; they never expand the aggregation source count into server Runs.

## Android same-Build analysis

`analysis/android/analyzer.py` is selected only by trusted android/jacoco project
identity. Operator-owned runtime configuration and helper installation validation
live in `toolchain.py`; absent/invalid installation preserves the explicit
analysis-not-available failure. Java shares the production worker process group,
lock lease and audited command runner. It validates all exec entries, merges only
the selected Build's Runs, and publishes completion-protected Cycle/orchestration
results. `lines.py` aggregates fixed root/path/line contributors; raw SMAP aliases
are checked through `storage/android_source_mapping.py` and bounded immutable
SMAP intervals. Engine/policy/parser/tool identities participate in input identity.

The shared `jacoco-0.8.16-asm-bounds-v1` profile is an explicitly derived core:
`android_sdk/helper/engine-profile.json` pins upstream/writer/derived SHA values.
Only ASM's finite per-method computation budget changes. `verify_helper` checks
the source inventory, dependency allowlist, exact derived bytes, marker and
upstream lineage outside the runtime classpath; the build producer shares this
gate. AGP native instrumentation and server helper use the same profile, while
the device runtime remains upstream. Profile/installation identities enter new
Build proof and immutable result identity; existing results are not rewritten.

Full Build source inspection (`build_sources.py`) is separate from the fixed main
Git diff. ReportStore reads engine-tagged instruction evidence rather than LLVM
regions. Generated snapshots, nested Git roots, external resource classes and
local AAR jars retain explicit origins; protocol details are in
`docs/android_protocol.md`. The compiler-history and MR proof boundaries appear
below. Android inputs and independent evidence stay outside LLVM compaction.

### Android compiler history

The Android owner first publishes each analyzable Build independently under
`android-build/<cycle>/<build>/<input>`, with completion/output integrity and exact
retained source snapshots. Formal derivation keeps current instruction counters
and denominators and records historical resolutions separately. The locked helper
emits typed symbolic operands, stack/reaching-value dependencies, reachable nodes
and labeled normal/ordered-exception edges. `structure.py` and `flow_proof.py`
compare complete unchanged methods or source-bound dependency/control slices.
Pure unrelated assignments are excluded only through the reaching-value proof;
branches, heap/call effects, dependencies and relevant exception paths remain.
Source coordinates normalize through shared `origins.py`, including exact SMAP
bindings. Unreadable/external origins do not become source proof; compiler-only
no-line/FakeKt scaffolding stays a distinct typed identity and cannot create a
report line. `correspondence.py` and `renames.py` map fixed sources directly,
requiring exact root/module identity and unique main-Git rename provenance.

Graph evidence is bounded per method; unsupported/over-budget graphs are recorded
explicitly and cannot authorize fragment inheritance. Policy `android-method-graph/3`,
helper/dependency/source digests and every consulted mapping enter new result
identities. Old reports are never rewritten. The extra ASM analysis dependency is
helper-only; AGP instrumentation retains its existing four pinned Jar inputs.

Historical method-structure decoding streams immutable evidence files rather than
materializing full text and split-line copies. The decoder also accepts text for
small fixtures; both paths preserve identical operand/graph validation and proof
semantics. Decoded graphs remain owned by one analysis invocation.
New Android results use `android-method-structure-gzip/1`: on exact fixed-object
absence, after fresh classification the private staged helper TSV is streamed into
`engine/method-structure.tsv.gz` plus `.tsv.storage.json`. Completion descriptors
bind physical output bytes; the storage descriptor binds the exact logical TSV
SHA/size. `structure_storage.py` owns deterministic gzip, logical validation and
legacy TSV reads; `structure.methods(Path)` exhausts that stream before returning
a graph. The format participates explicitly in inputs and through the existing
engine source inventory, producing fresh immutable identities. SourceFile/SMAP,
class/probe/root/module, operands, graphs and all counters remain unchanged.
There is no cross-Build object pool or Android input compaction. A03b2 exact
completed-object hits stream the existing graph directly, as described below. See
`docs/android_structure_storage.md` for bounds, interruption and rollback.
Each `SourceCorrespondence` also owns its lazy source mappings and cached digest.
The first lookup of a new source pair invalidates the digest; repeated line proofs
reuse the same immutable mapping snapshot hash. No cache is shared across workers
or Build comparisons, and the serialized digest inputs remain unchanged.

Its frozen-source `git diff --no-index` explicitly disables color, external diff
and text conversion. User Git display configuration cannot change the patch bytes
consumed by the formal source-correspondence parser.

`storage/android_evidence.py` reads completed independent full-line evidence for
the existing MR projector. Only raw complete same-Build lines qualify there;
formal inherited counters never replace raw historical full hits. The projector
also consumes formal-bound compiler exclusions when independent candidates are
unavailable. Only the exact current Build, complete unchanged source bytes and
matching main root/module binding can restore `not_measurable`; measured raw
instructions veto that exclusion. Historical/mapped gray states are not inherited.
This preserves the existing positive-hit and partial-red rules. MR presentation
identity versions this behavior; classification loading stays in the cold snapshot
owner and issued views remain frozen. The projector
maps each source directly to current fixed Git, retains uniqueness/rename vetoes,
and checks variant/application/process/scope and known root/module bindings.
Build consumers use the parsed `manifest` returned by `CoverageStore.get_build`;
the internal SQLite `manifest_json` column is not part of that public interface.
Projection fixtures must mirror this boundary so identity failures are exercised
through the production store shape rather than raw database rows.
Exact Android refs still merge selected independent candidates. The report reader
uses `storage/android_selection.py` to omit only verified later whole-Build exact
duplicates with an earlier exact Run-superset consumer, preserving first-hit
input/export identity even for future MR heads. Different tool/policy/structure
versions remain incomparable. Discovery keys include all candidates; the resolver's
existing cold computation owns selection and loading together, so warm snapshots
and concurrent requests do not repeat selection hashes. Equal refs alone do not
imply identical formal and MR classifications. Independent completions enter
presentation identity, so late old-Build evidence refreshes new views while issued
views and formal success remain immutable. Android raw inputs and this independent
result root remain outside LLVM compaction. Resource measurements and cleanup
acceptance are recorded separately from projection semantics.

New independent results use `android-independent-raw/1` and publish complete raw
facts, classification, retained intermediates, and a completion-bound fixed
reference. The current formal `android-formal-evidence-delta/3` reads exact
completed current raw and fixed evidence, then publishes history, diff, and
a [frozen full-source projection](../../docs/android_build_source_projection.md).
Earlier `android-formal-raw-reference/1`
results still verify their local fixed data and declared intermediates. Recovery
derives the exact independent input by stripping the formal-only format, reference and source projection fields.
See [independent storage](../../docs/android_independent_storage.md).


Android publication freezes normalized evidence and classification before
pruning private staging. The independent command record keeps an exact merged
exec receipt for reconstruction from original same-Build inputs. See
[consumed intermediates](../../docs/android_consumed_intermediates.md).


Formal `android-formal-fixed-reference/1` uses its exact current-raw independent
for the current graph/descriptor, class metadata, source/class/chain indexes and
frozen snapshots. Analyzer supplies these verified paths/bytes to history and
full-source materialization; formal local outputs omit only those fixed copies.
Local classification, merged exec, full formal history/diff/source details remain.
Independent still generates fixed data; new fixed-reference independents share
completed same-Build persistence through the explicit contract below. See `docs/android_formal_fixed_storage.md`.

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

On an exact hit the analyzer avoids staging bundle indexes and snapshots.
`fixed_storage.externalize` hashes canonical index bytes and actual source
payloads against the pinned completion, alongside the newly staged class metadata.
The helper continues original class/exec verification and generation of Run outputs.

A03b3 `fixed_graph_clone.py` acts after fresh generation and compression on a
new fixed identity. A matching sibling completion supplies a filesystem donor
hint. The private clone must match the fresh gzip before replacing it.
Rejected donors are skipped, and the fresh gzip remains available as a fallback.
The selected graph must still exhaust the codec against the freshly generated
gzip and descriptor identities before publication. The worker records the clone
outcome and rejected candidate count in the independent command evidence.
Available helper command records are retained in failed staging even when the
helper exits unsuccessfully or normalization fails.


New formal `android-formal-evidence-delta/1` replaces only expanded whole-Build
formal persistence. `android_formal_evidence.write` compares the original
history result against exact raw plus ordered attempts, including failed prefixes;
it restores state/successful sources without changing counters or source details.
The real codec/contract/analyzer sources enter producer identity. Publication,
replay and recovery validate the full logical proof and exact raw/history closure.
Contract and compatible rollback: `docs/android_formal_evidence_storage.md`.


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

The formal producer streams validated rows/resolutions to an exclusive private
file through `android_formal_evidence.write`, without accumulating compact
changes/attempt wrappers. It retains canonical bytes, logical proof, flush/fsync
and existing publication gates. Audit `encode` remains materializing. Both
delta/1 and delta/2 revalidate every declared historical completion, owner and
full independent/fixed dependency before publication, replay or recovery success.


Delta/3 streams compact fixed rejections through `android_formal_evidence.write`
while preserving complete successful proofs and inheritance order. Publication,
replay and recovery validate all declared history dependencies across supported
formats. Existing-orchestration replay binds its stored report reference to the
verified formal input, completion and summary, and uses the report reader's
publication-time check before re-fsyncing both results and their ancestry.
Validation and sync failures preserve prior success and permit exact replay
retry without rewriting published outputs. Encoding, source identities and rollback are defined in the
[formal evidence contract](../../docs/android_formal_evidence_storage.md#fixed-rejection-role-delta3).


MR-only invocation-local graph proof reuse is implemented in the fixed reader;
publication, helper lookup, completed replay and history calls remain stateless
and fully verify logical streams. Real changed fixed/formal contract and structure-codec SHA remain
in toolchain policy sources and may require first-identity raw/fixed coexistence.
See [MR cold validation](../../docs/android_mr_cold_validation.md).

Independent raw publication supports `android-raw-contributors/1` under `inputs.raw_storage`. The local codec preserves full normalized fields and ordered contributors, while formal/history/full-source consumers receive the original complete dictionaries. Real codec/source policy identities enter new immutable inputs and fixed objects; no helper or algorithm changes. See [raw storage](../../docs/android_raw_storage.md).

Canonical raw source/contributor tables are result-local and versioned. `storage/android_raw.py` restores full ordered rows before formal/history/build-source consumers; the producer explicitly declares the selected raw policy. Source-index/fixed ownership, normalization and historical algorithms remain unchanged. See [raw storage](../../docs/android_raw_storage.md).

Class-format canonical raw uses `android-raw-classes/1`; lines/history/build-source consumers still receive the full original ordered class/method identities and occurrence facts. Actual analyzer/codec policy-source changes create fresh immutable input/fixed/raw/formal identities. No class/source/compiler ownership, history or helper algorithm changes. See [raw storage](../../docs/android_raw_storage.md).

Canonical raw production selects `android-raw-occurrences/1`. Only the codec owns its strict four-element occurrence representation; lines/history/build-source and formal consumers receive original full dictionaries/types/order. Real source/policy inputs publish fresh identities. See [raw storage](../../docs/android_raw_storage.md).

## Startup-pinned platforms

`AnalysisConfiguration.enabled_platforms` is immutable. The process adapter passes
its startup selection through private argv alongside the registry snapshot; the
worker rechecks OS and registry consistency before dispatch. Android-only has no
required developer directory, and its evidence runner removes inherited
`DEVELOPER_DIR`. Trusted Cycle.project gates engines before platform execution.
Dedicated LLVM analyzers reject disabled iOS before workspace/tool initialization.
Diagnostic CLIs read the deployment JSON (optional `--config`) and require its
runtime to match `--runtime-root`; they cannot re-enable a disabled engine.
Evidence identities and historical completion validation are unchanged.

The process adapter sets child `cwd` to `source_paths.REPOSITORY_ROOT` without
changing the service cwd or injecting PYTHONPATH. Thus the private `-m` worker
imports the matching checkout even when the service starts elsewhere or the
caller cwd contains an unrelated package. Process-group and inherited-lease
ownership retain their existing owners.

## Memory side channel

The scheduler passes the actually claimed generation/round through a context-local observation boundary. Each real process creation registers its existing attempt/PGID with the optional monitor; only the original owner confirms group termination. Explicit iOS, Android independent/formal, and tool spans leave command/coverage output fields unchanged. Android analyzer source spans still participate in the original policy_sources identity and may create fresh fixed/raw/formal objects. Details: [memory](memory.md).

## Android measurability

`analysis/android/measurability.py` is the single file/line classifier used by
formal diff, full Build source, strict/mapped MR and diff-only. It combines narrow
file facts, fixed source-scope component evidence and startup-frozen project roles;
App roots/actual inputs and measured instructions veto exclusions. Missing scope
is explicit unproven authority, while damaged required context rejects. Context
policy/config/scope identity participates in engine/results and MR cache keys.
`analysis/android/inputs.py` owns the normal/migration independent identity recipe.
Only offline operations import the one-time raw/fixed reuse adapter.
[Contract and migration](../../docs/android_measurability.md).

### Android material distribution

The service pins the standalone android_materials release with distribution.json.
The helper still has its own installDist source and JAR identity. Toolchain
policy sources include the shipped material modules. The classifier fingerprint
includes lexical, path and scope code. A code move requires fresh additive
classification references before startup. Preserve historical completion and
use [offline refresh](../../docs/android_packaging_cutover.md).
