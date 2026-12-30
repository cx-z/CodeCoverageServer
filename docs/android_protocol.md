# Android / JaCoCo registration, receipt and analysis protocol

This CodeCoverageServer contract is part of [CodeCoverageHub](https://github.com/cx-z/CodeCoverageHub). Android Coverage Debug build tooling, main-process runtime collection and the JaCoCo helper live in [JaCoCoCoverageKit](https://github.com/cx-z/JaCoCoCoverageKit). The server implements same-Build analysis, compiler-proven history and MR projection; helper installation and deployment are separate requirements.

The P1 sections below define the receipt layer; receipt alone does not provide a report or prove SDK/device acceptance. Later sections describe the implemented analysis and history layers. Query `GET /api/v1/capabilities`
with packaging (or operator compatibility) credentials: Android registration is
available; `analysis` is true only with a valid operator-installed analyzer. `/health` is unchanged. Run credentials cannot read
capabilities or Builds; packaging credentials cannot upload Runs.

## Registry and database

Registry schema 1 remains iOS/LLVM. Schema 2 requires each project to declare
`platform` and `coverage_engine`; only ios/llvm and android/jacoco are supported.
iOS retains `allowed_bundle_ids` and optional `compiler_repository_names`;
Android instead requires `allowed_application_ids`. Common fields remain
project/display_name/repository_path/gitlab. No request chooses a repository,
GitLab host or command. The private worker receives the same normalized snapshot.
SQLite pins project platform identity across restarts, including projects with
historical Cycles. A project cannot be repurposed for the other platform.

Storage schema is v5. The v4-to-v5 transaction rebuilds builds/runs, preserves all
old columns and bytes, indexes and triggers, adds platform/engine identities and
immutable Run identity protection, checks foreign keys, then sets user_version.
Android leaves every Mach-O/dSYM/UUID column NULL; iOS defaults remain ios/llvm.
Account and scheduler stores accept v5. Old servers reject v5.

**Deployment is a separate operation.** CoverageStore construction initializes or
migrates the supplied database. Do not point tests at a running database. Stop
writers and take a consistent database/registry/data/analysis snapshot before an
upgrade. Rollback needs that complete snapshot with writes stopped; reverting
Python alone is unsafe. Preserve and isolate inputs received after the snapshot
for later replay. No real migration or deployment is implied by these tests.

## Build manifest schema 2

Required exact fields:

- `schema_version:2`, `platform:"android"`, `coverage_engine:"jacoco"`;
- UUID `build_id`, `cycle_id`; fixed full `git_sha`, `target_sha_at_build`, `merge_base_sha`;
- `application_id`, `variant`, `version_name`, positive integer `version_code`;
- `jacoco_version:"0.8.16"`, `process_scope:"main"`, `scope_policy:"all-packaged-v1"`;
- `toolchain` with exactly `agp`, `gradle`, `kotlin`, `jdk` nonempty strings;
- `artifacts` with exactly `apk` and `analysis_bundle`, each containing filename,
  lowercase SHA-256 and positive size. Filenames are `app.apk` and `analysis_bundle.zip`.

POST multipart consists of manifest text and these two role files. Per-artifact
and expanded-archive bounds apply. ZIP traversal, links, duplicate names,
encryption, unsupported ZIP codecs and excessive compression ratios/counts are rejected without extraction. Metadata is bounded to 64 KiB and each bundle JSON index to 16 MiB; malformed/nested JSON fails explicitly.
The APK is an internal sensitive artifact, kept under private Build storage with
mode 0600. No download endpoint is added.

APK `assets/coverage/build.json` must contain the manifest identity fields above
except artifacts/toolchain/scope_policy. Additional server_url, restricted run_upload_token and optional exact
run_aggregation_contract:"android-run-aggregation/1" fields are allowed. The extracted token is never copied into
manifest, SQLite, logs or responses. Binary AndroidManifest package/version fields
must agree; DEX checksums and class inventory are checked.

## Analysis bundle schema 1

Required entries: `source-index.json`, `class-index.json`, `build-chain.json` and
exactly the referenced source/compiler/pre-JaCoCo files. This is a new production
contract, not the P0 snapshot format.

`source-index.json` has schema_version=1, roots and files arrays. Each root contains
source_root_id, kind (`main`/`embedded`), commit, gitlink_path (nullable). Main roots
bind the fixed Build commit; main file bytes must equal fixed Git blob bytes.
Embedded snapshots bind their independent commit; when a parent gitlink exists,
its exact path/commit must match the fixed parent tree. Non-gitlink independent
roots use null gitlink_path. No client path is opened and no arbitrary child repo
is fetched. Embedded snapshots remain within the authenticated trusted packaging
boundary; a digest is not independent proof of compilation or of a hostile builder.

Files contain source_root_id, path, archive_path, sha256, module_id. Root/path
identity is unique. `class-index.json` has schema_version=1 and classes array.
Each entry contains name (internal name), archive_path, sha256, compiler_path,
compiler_sha256, module_id, source_root_id, source_path, source_status,
class_id (unsigned CRC64 decimal string), probe_count (nonnegative integer).
Business entries use `bound`; external dependencies use `external/no_source`,
null source identity and `external:` module IDs. Original bytes, internal name,
SourceFile, compiler bytes and digest are checked; preinstrumented originals fail.
Class IDs are recomputed with the locked JaCoCo rule. The bounded DEX reader
resolves the real pinned Offline.getProbes method signature and constant-register
arguments, checking class ID, internal name and probe count together. A matching
long constant elsewhere is insufficient. Interface clinit probe prefixes and
zero-probe initializers are supported. Executable classes cannot silently omit
instrumentation. A Build must contain bound source with probes. Exec-to-original
class semantic analysis uses the installed T10 helper; receipt alone is not analysis.

`build-chain.json` has schema_version=1, build_id, variant, modules (sorted unique
actual class module IDs), source_before_sha256, source_after_sha256, transforms,
dex_generated, instrumentation_exclusions. Both source digests bind the frozen source-index bytes. Unequal
compiler/archive hashes require ordered transform records with transform/before/
after identities and connected endpoints. They do not bypass APK class-ID checks.
This preserves the trusted packaging boundary; it is not reproducible-build proof.
`dex_generated` entries contain name and origin. D8's additional
`<origin>$$ExternalSynthetic...` classes must be explicitly listed, synthetic in
DEX, originate in an archived class and have no own JaCoCo probe method. Only the
fixed JaCoCo runtime namespace is otherwise outside the original class inventory.
Unsupported D8 transformations fail closed rather than silently dropping modules.
`instrumentation_exclusions` is an exact name-to-rule map computed by the server's
locked AGP 8.10.1 COPY policy, not a caller-defined filter. These classes stay in
the source/class inventory with zero applicable probes. The actual AGP R-prefix
rule also copies basenames such as Result and ReversedList; this engine limitation
is recorded explicitly, not described as covered source. Missing, invented or
mismatching exclusions fail registration. The pinned COPY rules also cover
Manifest prefixes, BuildConfig, JaCoCo runtime and JUnit RunListener classes.
T08 must produce this inventory from the public build pipeline, including
flavored/generated sources and all independent business roots.

Publication reuses size/SHA streaming, staging, fsync and atomic rename, with
transactional pending promotion. Interrupted Android publication after rename and
before SQLite commit resumes only when every path and byte matches the new verified
staging input. Symlinks and conflicts fail without replacing the old input. The
existing files and directory ancestry are re-fsynced before commit; registered
Android replay also verifies persisted payload/artifact bytes. Exact content replay is idempotent; changed
content under the same ID conflicts. No Mach-O fields are accepted for Android.

## Run metadata schema 2

Required fields: schema_version=2, platform=android, profile_format=jacoco_exec,
application_id, variant, jacoco_version=0.8.16, UUID run_id/cycle_id/build_id/device_id/
launch_id, positive process_id and ISO captured_at. Optional app_state and
trigger_reason are retained. Optional aggregation follows the versioned contract below; raw objects receive no new defaults.

The existing multipart text fields metadata/sha256 and file field profile remain.
The upload filename is `<run_id>.exec`; durable filename is always `payload.exec`.
Identity and gzip transport both remain supported. The existing single-member,
CRC, encoded/decoded length and size constraints apply. Python checks bounded
JaCoCo block framing, including truncation; no Java analyzer runs during upload.

Receipt echoes run/cycle/build, SHA, size, metadata_sha256, profile_format and
pending/uploaded state. Canonical metadata SHA uses the exact supplied object,
without default new fields. A 202 receipt means durable pending input, not a report.
Run/Build app, variant, runtime and platform identities are rechecked before
promotion. Conflicting pending input remains stored with run_build_mismatch and
is not scheduled. Android uploaded Runs and Build pending promotion persist the requested generation
inside the same SQLite transaction. HTTP only wakes this durable generation;
restart recovers it even if the process died before wakeup or receipt. Replays do
not request another generation. iOS retains its existing scheduling contract.

The production orchestrator rejects Android at engine_dispatch with
android_analysis_not_available when the operator-owned analyzer installation is absent or invalid. The generation fails, inputs and
previous success remain. No LLVM path receives Android data and no stub report is
published. Cleanup retains all Android and unknown-engine Cycle inputs/results;
resource/deployment requirements are documented in runtime_deployment.md and
runtime_data_lifecycle.md. iOS raw/indexed hashes, provenance, receipts
and retained baseline semantics are unchanged.

## Android Run aggregation contract 1

Packaging-only `/api/v1/capabilities` advertises Android
`run_aggregation_contract: "android-run-aggregation/1"`, independently of installed
analysis availability. Prepare freezes only that exact value into private context
and APK `coverage/build.json`; build/Gradle/finalize/register check agreement and
unchanged APK bytes. Older/unknown capabilities and old packages remain raw. Run
credentials do not query this endpoint, and `/health` carries no capability.
The unreleased SDK candidate also requires device/resource acceptance and defaults
to raw; capability alone is not enablement or deployment evidence.

Schema-2 `aggregation` has exactly schema_version (integer 1), a nonempty UTF-8
merger_version up to 128 bytes, and sources (2–64 objects). Each source has exactly
run_id, launch_id (canonical UUIDs), process_id, captured_at, size, sha256 and
metadata_sha256. Integers are positive signed-64-bit values; hashes are lowercase
SHA-256; timestamps use the existing ISO contract. Sources are strictly sorted by
unique Run ID, exclude the outer Run and cover at least two launches. Other identity
fields inherit outer Cycle/Build/device/app/variant/runtime. Aggregate trigger_reason
is cross_launch_merge and app_state is unknown; launch/process/time belong to the
new aggregate, not a source. Canonical complete metadata is bounded at 64 KiB and
uses sorted compact UTF-8 JSON without added fields. Unknown fields/type coercions
are rejected. Ordinary raw Android canonical metadata remains unchanged.

The payload stays jacoco_exec with `<run_id>.exec` and durable `payload.exec`;
multipart/gzip, framing checks, real Run rows, immutable replay, strict echoes,
pending promotion and transactional generation use the existing owners. No virtual
source rows or database migration is added. Source declarations do not prove
probe equivalence, relax class/app/runtime matching, authorize source deletion or
alter denominators/MR semantics. A source direct Run and an aggregate may coexist;
same-Build upstream OR remains idempotent. Original APK/bundle/exec retention is
unchanged. A server that accepted aggregate metadata cannot be downgraded directly
to a version rejecting it. Distribution/deployment remain separate operator steps.


## P2 bundle schema 2 and source provenance

The outer Build/Run schemas remain 2. New packaging uses version 2 of all three
bundle indexes; version-1 immutable inputs retain their original interpretation.
This is not a client/server negotiation matrix.

Source roots now carry explicit `gitlinks` for main/embedded roots. Nested
embedded roots can name `gitlink_parent_source_root_id`; the child commit must
match that parent's frozen gitlink entry. Main-tree links are independently
checked against registered Git. Embedded snapshots and their nested link tables
remain inside the authenticated trusted-build boundary; the server does not
fetch child repositories or open a client path.

A `generated` root has the same commit as its `parent_source_root_id`, null
`gitlink_path`, and `generation: {module_id, tasks}`. Each task records its public
Gradle task identity, observed input digest and exact generated path-to-SHA map.
Their union must equal the generated source snapshots. Generated source text is
not represented as a Git blob. This includes Java annotation-processor output
created during the actual compiler task. Ordinary source inputs are hashed before
and after real compilation; original compiler class bytes are frozen immediately
at task completion, separately from the final host-transformed/pre-JaCoCo stream.

Class index 2 retains compiling `module_id` and adds `source_module_id` and
`source_mappings`. Each SMAP file ID resolves through an exact archived class
alias to one frozen source root/path/module, or an explicit no-source declaration.
The server recomputes those bindings from actual SourceFile/SourceDebugExtension
bytes. Kotlin inline-generated classes can therefore preserve a different
source-declaration module and caller identities. `inline/no_source` requires an
actual external declaration alias. It may have fixed caller fragments or contain
only the external lambda declaration; it cannot turn missing external source into
covered code. The locked Kotlin FakeKt line-1 intrinsic is explicitly synthetic
and not measurable. A missing or
ambiguous alias is rejected. All applicable contributors to a fixed line are
aggregated; partial instructions remain uncovered.

`generated/no_source` represents AGP-generated R/BuildConfig/Manifest classes,
including resource R classes generated from external AAR namespaces. These stay
in inventory with their exact original bytes and fixed COPY exclusion. They are
not a way to classify Result or other source-capable business classes as generated.

Build-chain 2 adds `pipeline` containing effective toolchain, plugin binary hashes,
resolved artifact hashes/namespaces and selected project module variant/Git-root
identities. Project AARs come from public library variant artifacts, including
nested `libs/*.jar`; final analysis classes still come from public ALL scoped
classes. Artifact bytes are checked against their build-time hashes. No private
intermediates path is a production interface and no caller-selected exclusion
list is introduced.

Class `artifact_origins` records the exact resolved providers. Identical bytes
shared by multiple precompiled providers use a composite class identity; differing
candidate bytes are rejected. Source-less project AAR wrappers are explicitly
`kind:precompiled`, distinct from source-capable project modules. Their Git module
identity is retained and they cannot silently absorb source-bound business code.

Locked D8 inventory recognizes ExternalSynthetic classes, interface `$-CC`
companions and `-IA` initialization arguments. Each requires an archived origin
and actual synthetic flags. Companion probe bindings must exactly equal their
original interface ID/name/count; other generated classes cannot carry probe
initializers. Java 11 ConstantDynamic accessors use the observed D8 Object/String/
Class signature, retain exact Offline.getProbes validation and require original
class version 55 or later. Unknown forms fail closed. Reference suffix definitions:
[R8 synthetic naming](https://r8.googlesource.com/r8/+/bda1963aab410bb49245e83171f569d2bd77f42f/src/main/java/com/android/tools/r8/synthesis/SyntheticNaming.java).

Bundle JSON indexes are bounded at 64 MiB each and archives at 200,000 entries,
in addition to existing per-artifact/expanded-byte limits. APK metadata remains
bounded at 64 KiB. These bounds accommodate actual full-module APK inventories;
they do not remove byte, duplicate, symlink, traversal or ratio checks.

## Installed same-Build analyzer

The trusted project/engine dispatch now has a separate JaCoCo analyzer. Missing
or invalid operator-owned `config/android_analysis.json` returns
`android_analysis_not_available`; it never falls back to LLVM. That private
runtime file names exactly `java` and `helper_home`. The installation must use
JDK 21, locked JaCoCo dependencies with SHA verification, and an `engine.json`
from the helper's installDist task whose source/jar identities still match.
Do not put this runtime file or installed binaries in Git.

The maintained `jacoco-0.8.16-asm-bounds-v1` profile uses a clearly marked derived
core pinned by `android_sdk/helper/engine-profile.json`. Its only upstream class
change sets the locked ASM writer's finite per-method allocation/operation
budgets (256 MiB / 2 billion); probe rules and the upstream device runtime remain
unchanged. The helper source, upstream Jar/writer SHA, derived Jar SHA and embedded
provenance marker are verified. Upstream core is retained outside `lib/` and may
not shadow the derivative. No client-controlled executable path or profile
selection is accepted by analysis.

The generic Coverage Debug producer binds this profile at prepare and checks the
installation manifest SHA at build/export/finalize. Its build-chain
`plugins` proof additionally records `coverage-engine-profile:<id>` (derived core
filename/SHA) and `coverage-engine-installation:<id>` (engine.json/SHA). These are
tool identities, not APK source exclusions or module selectors. Historical
Builds without these additional proof entries remain immutable and can be
reanalyzed using the installed engine, with a new result identity.

The helper validates every exec class name/ID/probe count before same-Build OR.
All archived classes participate in validation; only fixed-source contributors
participate in source analysis. External/no-source and COPY exclusions remain
explicit. Java runs under the existing controlled worker process group and
inherited runtime-lock lease, with a 120-second timeout, 512 MiB heap and bounded
CPU worker count. Tool, dependency, JDK, policy and source-parser identities are
part of result identity.

Results retain merged.exec, XML, method counters, normalized root/path/line
contributors with SMAP identity, source/class/build-chain indexes, full input
identity and completion. Publication fsyncs files/directories before immutable
rename. A completed Cycle result can recover an interruption before orchestration
publication. Failures retain input and latest success.

Existing report/file URLs expose the fixed main-Git diff and separately
`build_source_files`, whose file IDs include root and path. Build source details
read the selected file from the [frozen source projection](android_build_source_projection.md)
or the legacy materialized detail. The MR denominator comes from the MR diff.
A main gitlink change
never expands child source into MR lines. Formal cross-Build inheritance and
historical MR projection use the separate P3 evidence paths described below; no LLVM evidence reader consumes Android
results. Android Cycle inputs/results remain outside LLVM compaction; no Android
raw exec deletion or compaction is implemented.
The capability flag is not a substitute for the P2 device/report acceptance gate.

## Read-only credentials

Android report/file endpoints retain the existing fixed read-only authorization
policy: authenticated operator, packaging and run_upload credentials may read
report data. This is an explicit product decision; restricted machine write
capabilities and packaging/Run/GitLab/Web credential separation remain unchanged.
Configured anonymous-read behavior and existing iOS reads are preserved.

The SDK receipt boundary requires integral JSON size and a string received_at in
addition to exact IDs/digests/state/typed flags. Fractional sizes and numeric
timestamps remain unacknowledged; corrected exact replay receipts can finish
acknowledgement without changing Run identity or scheduling generation.

## P3 history evidence and display

The helper emits `engine/method-structure.tsv`: method descriptors/access,
typed symbolic operands, executable target coordinates, exception ranges, stack
boundaries, reaching-value dependencies, reachable nodes and labeled CFG edges.
New server results retain these exact logical bytes as versioned
`engine/method-structure.tsv.gz` plus a completion-bound logical SHA/size
descriptor; legacy TSV remains readable. Physical completion identities remain
distinct from logical evidence identities. This internal representation changes
new immutable input identities without changing upload/helper/browser contracts,
proof fields or retention. See [structure storage](android_structure_storage.md).
`android-method-graph/3` participates in new result inputs; older policy results
remain immutable/readable. Each Build retains exact source snapshots and raw
same-Build instruction evidence under its own completion. Formal resolutions
bind source Build/commit, input/completion/mapping SHA and policy, without changing
raw exec, instruction counters or current denominators.

Unchanged methods and dependency/control-closed slices can inherit across class
ID changes. Changed independent fragments inside branches/loops/handlers can
remain eligible; changed value/control/exception/source dependencies reject only
unproven decisions. SMAP origins are resolved per instruction, not by requiring a
whole debug blob to match. Compiler-only no-line and locked FakeKt scaffolding
remain typed non-source identities. Unknown external origins cannot supply source
proof. Fixed root/module identity and one-to-one main-Git rename proof apply.

The helper adds pinned ASM-analysis 9.11.1 solely for graph extraction. AGP native
instrumentation keeps the previous derived-core/core-ASM/commons/tree classpath;
probe and runtime semantics are unchanged. Graph extraction has per-method node,
local-slot/product and operation bounds. A bounded-out/unavailable graph is
recorded and cannot authorize a fragment. Process heap/CPU/timeout/lease controls
remain unchanged.

Independent raw complete-line evidence also feeds MR projection directly to the
current fixed Git snapshot. Historical partial is not a green candidate. Exact
refs still merge history; formal and MR classifications/denominators remain
separate. Late old-Build Runs can refresh independent evidence even when no current
Build exists, without publishing a false formal success. Presentation completion
identities, page version, full three refs and actual row identity remain mandatory.

Formal report and Cycle Web references include optional platform/engine/variant,
line_policy and root-isolated build_source_files. Extension resolver JSON retains
its legacy six-key report reference. Optional `X-Coverage-Engine: jacoco` and
`X-Coverage-Variant` response headers provide labels without breaking old clients'
exact-key JSON validation. Equal refs alone do not force strict classification;
non-strict extension views retain measurable=0 and percentage=null. Four states,
existing URLs, credentials and old iOS consumption remain unchanged.

Strict classification also compares every path/new-line state with the completed
formal snapshot; identical aggregate counts with different rows remain non-strict.
After valid complete hits are considered, verified current raw instruction counters
retain uncovered/partial rows even if a historical source is missing or unreadable.
Such historical failures do not remove current measured rows from the MR denominator.

Stage evidence and the P3/P4 boundary are in the platform development status.

## JVM non-executable source rows

The explicit configuration filename policy also excludes `build.gradle`,
`settings.gradle`, their `.kts` counterparts, `gradle.properties` and
`gradle-wrapper.properties`: these configure the build and are outside the APK
runtime coverage scope. Arbitrary `.gradle`/`.kts` files and directories named
`gradle` do not acquire that exclusion automatically. Formal, Cycle and MR
analysis identities are versioned when this shared policy changes.

The server classifies reliably proven Java/Kotlin blank, comment-only and complete
package/import physical rows as `not_measurable`, using the complete fixed source blob. Formal diff,
full Build source and strict/mapped MR projections share this proof. The JVM
lexer is separate from the native declaration lexer: nested Kotlin comments,
templates and multiline strings, Java text blocks and quoted comment markers
cannot produce false exclusions. Java files containing pre-lexical Unicode
escapes remain conservatively unclassified by this lexical proof.
The same Java escape veto applies to compiled zero-counter exclusions because
pre-lexical translation can also change physical line coordinates.

Instruction evidence takes priority over a JVM lexical exclusion. Partial lines
remain `uncovered`; missing mappings, declarations without independent proof and
ambiguity remain `unknown`. Absence from JaCoCo's line table alone is never a
non-executable proof. Existing published results remain immutable; reanalysis
uses a changed engine input identity and MR presentation cache version.

`source-classification.json` is an optional completion-protected analysis output
with schema 1 and policy `android-source-classification/2`. It binds each source's
root, path, module and SHA to individually proven nonmeasurable rows. The server
streams original method/instruction line inventory and reads the actual pinned
JaCoCo XML counters. A narrow expression-free declaration/delimiter candidate
requires all related classes selected and every positive-counter method present
with original line information. An original instruction mapped exactly to a row
with no normalized positive instruction counter can separately prove a filtered
zero-counter row. Missing line tables, excluded classes, incomplete inventory or
unresolved source/SMAP bindings do not authorize these exclusions. Graph budget
availability is not an equivalence proof and is not used to authorize exclusions.

Formal and full Build views always give measured/inherited instruction evidence
priority. MR compiled exclusions require the selected current Build, exact fixed
source bytes and matching root/module bindings; an old Build's gray row never
inherits through unchanged text alone. Legacy completed outputs without the
sidecar retain raw-hit validity but cannot authorize new compiled exclusions.
The reader likewise retains raw counters from a completed version-1 sidecar,
while declining its compiled exclusions under the stronger coordinate rule.
No public resolver JSON keys or strict DOM/SHA validation rules change.

## Ended MR lifecycle

Final MR archives replace old formal/full-Build-source reading responsibility;
original Android artifacts and raw/fixed/formal/history trees retire only through
the explicit offline exact-plan closure proof. Reopened rounds require a new
Build and a `round_confirmation` multipart envelope frozen during prepare. Exec
Run and original strict receipt formats remain unchanged. See
[final MR archives](mr_final_archive.md) for compatibility and failure behavior.

## Deterministic measurability contract

New build-chain schema 3 adds `source_scope_sha256` binding the canonical
`source-scope.json` payload. Existing source/class indexes and APK/DEX proofs remain
mandatory. Newly registered Builds require the source-scope contract; exact replay
of an already registered Build and old-package Runs retain their original receipt
semantics. Capabilities advertises `source_scope_contract: android-source-scope/1`.
Deploy the compatible server before switching shared packaging entry points.
The [scope/classification contract and migration runbook](android_measurability.md)
defines component evidence, roles, limits, normal input identity and offline migration.

## Independent packaging release

The complete producer uses manifest 2, class/source indexes 2, build-chain 3
and source-scope 1. Registration retains the original signed APK and exact
archive. The installation plugin digest identifies the producer's inventory
and instrumentation component. The installed server report helper has an
independent source and JAR manifest. Both use the same pinned derived core.
The server independently validates bytes, fixed sources, DEX probe identity,
scope, transform and owner consistency. A component declaration alone cannot
prove the behavior of an arbitrary compiler. See the
[provider and maintenance procedure](android_packaging_cutover.md).
