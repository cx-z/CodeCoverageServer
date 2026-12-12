# Android method-structure storage

Android publishes `android-method-structure-gzip/1` for new analyses. This is an
internal result representation, not a Build/Run upload or browser API change.
On exact-object absence the helper emits its original UTF-8 TSV and classification
finishes before compression in private staging. A03b2 exact completed-object hits
omit that extraction/output and compression; fresh classification streams the
bound gzip/descriptor with the same codec, never recreating plaintext. Formal
history reads its exact independent graph in either case. Original exec, APK/bundle, source/class/chain indexes,
source snapshots, raw instruction rows and independent completions are retained.
iOS retained baselines and cumulative-line schema 2 are unchanged.

## Identity and reading

Local independent contracts contain these fixed sibling paths. A03b1 independent
resolves them in its exact completed same-Build fixed object. Legacy local formal
keeps its copies; `android-formal-fixed-reference/1` follows its exact current
independent and that contract’s fixed owner, without local copies:

```text
engine/method-structure.tsv.gz
engine/method-structure.tsv.storage.json
```

The storage JSON has exactly `schema_version: 1`,
`format: "android-method-structure-gzip/1"`, `logical_size`, and
`logical_sha256`. Logical identity hashes the original TSV bytes, including line
endings. `complete.json.outputs` continues to record **physical file** size/SHA
for the gzip and JSON separately. Logical size/SHA never substitutes for those
physical descriptors or for a completion SHA. Historical resolutions bind the
new completion and input identities, preserving their Cycle/Build/source owners.

The existing engine source inventory and an explicit `inputs.structure_storage`
field version publication. Existing input sets and results are never rewritten.
`structure.methods(Path)` reads legacy TSV when it is the sole representation;
otherwise it requires the gzip and valid descriptor. Mixed representations,
symlinks, unknown formats, missing files, invalid UTF-8, gzip truncation/CRC
failure, logical size mismatch and logical SHA mismatch reject the graph.
The parser must exhaust the stream before returning a graph. Consumers first
validate their usual completion and all physical outputs. There is no fallback
to an unchecked second object when the selected representation is broken.

The descriptor is limited to 4 KiB, logical evidence to 8 GiB, and one TSV row
to 16 MiB. The writer enforces the same limits before publication; exceeding a
limit fails analysis and retains the previous success and accepted inputs rather
than publishing reduced evidence. Legacy TSV capacity is unchanged. Decompression
checks the declared total while reading bounded rows, including gzip EOF/CRC.

## Byte binding for reusable MR proofs

`rows(..., expected_physical=...)` is used only when the MR fixed reader may
record an invocation-local logical proof. It hashes the exact bounded descriptor
bytes that JSON parses, and hashes the underlying gzip bytes returned to the
codec as they are read. Full physical EOF/size/SHA, including member headers,
trailers and padding, must match completion before exhaustion can authorize a
proof. Replacing either role for decoding and restoring it before a path rehash
cannot grant success. Temporary plain fallback is forbidden in this mode.

The small private stream wrapper belongs to this codec invocation; it stores only
its input handle, digest/count and expected role. It is never a cached value.
Default plain/gzip callers omit the optional roles and retain their complete
physical-validation owner and existing logical checks. No storage-format change
or global proof state is introduced. See [MR cold validation](android_mr_cold_validation.md).

## Durability and concurrency

Compression uses gzip level 1 with an empty filename and fixed timestamp. A
one-MiB input buffer and row-length accounting avoid a whole-file bytes/string
copy. The writer uses exclusive output creation, closes the gzip trailer, fsyncs
the physical file, writes and fsyncs the descriptor, and only then unlinks the
private staged TSV. The existing publisher fsyncs every output and all staged
directories, writes completion, atomically renames the complete result, and
fsyncs destination ancestry. Nothing is published while compression is partial.

An encode, fsync, descriptor or publish failure retains unpublished failure
evidence through the existing `.failed` path and leaves accepted inputs and old
success unchanged. Retry creates new staging. An interruption after Cycle
publication but before orchestration uses existing verified-Cycle recovery.
Readers see only immutable published directories. The existing single worker and
runtime lease own publication; all codec state is invocation-local. The graph format itself creates no shared-object lifetime, reference counting
or cross-Build lookup. Current raw references are a separate formal contract,
described in `android_independent_storage.md`.
Android Cycles remain ineligible for LLVM cleanup.

## Costs and rollout

This reduces future generations only. It does not reclaim old generations or
backups. First-generation disk budgeting includes the original helper TSV and compressed
replacement simultaneously. A03b2 exact hits create neither private graph copy;
other helper inputs/intermediates and object validation still cost resources. Java analysis and decoded
historical graph memory are unchanged; graph reading adds decompression and a
logical hash pass while reducing physical I/O and completion hashing.

In a representative same-input replay, a 1,073,599,436-byte TSV became a
55,038,795-byte gzip and a 174-byte descriptor, saving 94.87% of the graph's
logical storage. First-generation staging peaked at about 1.35 GB for one
Build. The TSV, gzip, and descriptor occupied about 1.13 GB together before
the staged TSV was removed.

For capacity planning, budget separately for the retained APK, analysis bundle,
and Run payloads, one fixed object per exact Build input, and the retained
independent and formal generations. An exact fixed-object hit can still publish
new coverage results when the Run set changes. Replaying an already-published
input set reused its results with zero new persistent bytes and zero Java calls
in the same replay.

Before any separately authorized runtime rollout:

1. Validate this source with the installed helper and retained class/exec in a new
   private runtime. Check full line states/counters, proofs, source details, MR
   consumers, interrupted publication and per-generation resource budgets.
2. Record deployed source/helper identities and the current successful pointers.
   With writers stopped, take an operator-controlled consistent database,
   configuration, registry, accepted-input and analysis snapshot. A live SQLite
   file copy is not a consistent snapshot. Do not overwrite newly received inputs.
3. Deploy the new server reader/writer together. No database migration, helper
   rebuild, SDK package, raw-input deletion or existing-result conversion is
   required. New analyses publish new immutable identities through normal work.
4. Verify a newly published generation and both legacy/new historical reads.
   Leave existing generations and originals intact. Apply no cleanup or migration
   as part of this format rollout.

For rollback, stop writers and retain all post-snapshot input and new results.
Prefer a compatibility rollback build: remove the analyzer's `compress` call and
`inputs.structure_storage` assignment while keeping `structure.methods(Path)`
and its dual-format storage reader. Its changed engine identity publishes fresh
legacy results and can still read both formats. This is a reviewed source rollback,
not an existing runtime configuration switch. A pre-format server can read the
unchanged report JSON and physical completion files, but cannot directly decode
compressed historical graphs. Its original analyzer identities select or
regenerate legacy independent results from the retained raw inputs. Validate
that path, current report reads and installed source identities in isolation
before choosing an old-server rollback; budget the extra disk and analysis cost.
An operator may instead restore the complete stopped-writer snapshot and isolate
post-snapshot inputs for controlled replay. Never edit a completion, rewrite an
old published result or decompress in place to imitate an old identity.

Independent result duties may separately use `android-independent-raw/1`; see [independent storage](android_independent_storage.md). That independent version omits presentation copies. Formal may separately use
`android-formal-raw-reference/1` to consume its exact completed current raw. Graph physical/logical identity, gzip completeness, history and legacy TSV decoding remain unchanged.


A06a's separate `android-consumed-intermediates/1` policy removes only staged
method-lines/XML after consumption and fsync. It does not alter graph gzip,
logical descriptor, legacy decoding or history proof. See
[consumed intermediates](android_consumed_intermediates.md).

A03b1 adds explicit independent same-Build fixed references without changing this
contract’s graph/intermediate/raw/provenance rules. Fixed object dependency trees
are validated and retained through offline apply, including after candidate
isolation; no orphan-object collection or legacy migration is enabled. See
[shared fixed storage](android_fixed_storage.md).

A03b2 keeps this same representation and logical/physical validation contract.
Only fully verified durable exact objects authorize helper graph omission; paired
helper source/install rollout and rollback are in [fixed storage](android_fixed_storage.md).
