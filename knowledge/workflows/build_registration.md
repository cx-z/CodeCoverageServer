# Build registration workflow

1. **Entry:** packaging Token or operator compatibility `POST /api/v1/builds` multipart.
2. **Call chain:** router -> `BuildRoutesMixin` -> bounded multipart parser -> `CoverageStore.register_build` -> Cycle.project -> ProjectRegistry repository/Bundle allowlist -> Git and Xcode validators.
3. **Persistence:** manifest and artifacts stage under `data/.staging`, then publish using generic logical-role filenames; original safe upload names stay in the manifest.
   With startup `ios_macho_compression=true` (default false), validated iOS staging compresses only the manifest-selected coverage binary through the existing serial mutation boundary before publication. Unsupported/ineffective conversion keeps the ordinary file; source identity failures reject. Effective compressed bytes still satisfy the original manifest and exact-orphan recovery. Replay never converts published files. See `docs/ios_macho_compression.md`.
4. **Background trigger:** on both platforms, the Build, pending Run promotion results, and generation request share one SQLite transaction. A Build promoting one or more Runs adds one generation and HTTP calls `notify_persisted` after commit. A Build with zero promotions or an exact replay adds zero generations.
5. **Success:** created or idempotent replay response with the existing fields.
6. **Failure:** set/size/SHA/Git/UUID/ZIP/identity failures publish no partial Build; a replay cannot replace Build identity.

When storage fails specifically with `git_object_not_found`, the HTTP route may request one server-owned MR synchronization outside storage locks, then retry the same immutable manifest and untouched artifact streams once. Sync failure returns a safe 503; all original Git/merge-base and artifact checks remain mandatory. See `repository_sync.md`.

Repair normalizes only the synchronization arguments to lowercase, as storage already does for Git identity checks. It never rewrites the original manifest or its content hash, including when the supplied SHA text uses uppercase or mixed case.

Tests: `tests/server/test_api_contracts.py`, `tests/server/test_automatic_analysis.py`. Contract: `docs/api.md`.

coveragectl normally receives a known `cycle_id` plus packaging Token. That scope can GET/PATCH the known Cycle and POST/GET Build only; it cannot enumerate/create Cycles, manage accounts, retry analysis, or trigger cleanup. `--mr-url` remains only for an explicit operator compatibility credential.

Android schema 2 dispatches after Cycle.project validation to fixed apk/analysis_bundle roles, not Xcode. Binary APK package/version, fixed metadata, DEX inventory/probe class IDs, compiler/archive/source snapshots and Git/gitlink identities are checked before the existing atomic publication. D8 synthetic classes require explicit origin inventory; arbitrary exclusions are not accepted. Pending promotion rechecks schema/platform/app/variant/runtime identities; mismatches retain evidence. Production bundle schema and trusted-builder boundary: `docs/android_protocol.md`.

For both platforms, crash recovery checks the complete existing orphan against the newly validated staging tree and re-fsyncs exact matches before inserting metadata. Conflicts are preserved. DEX binding uses actual getProbes call arguments rather than a scanned long constant. Pinned AGP COPY rules require exact instrumentation_exclusions; executable missing instrumentation fails. The signed-real-APK verifier is android_sdk/verification/verify_p1_server.py (test-only, temporary runtime).

Deployment selection is enforced after trusted Cycle.project resolution and before
platform material staging. Android-only storage has no Xcode validator; an iOS
registration without an enabled, installed validator fails explicitly. This does
not relax original byte/Git/UUID/APK/compiler evidence or replay contracts.

Android new Builds require build-chain schema 3 with a SHA-bound source-scope
model. Receipt normalizes it into the same `android-measurability/1` used by
offline migration; replay of already registered exact bytes retains the original
early-return boundary. Missing new scope is an explicit upgrade error, never a
legacy classification fallback. Deploy and verify the advertised scope capability
before promoting new packaging tools. [Scope contract](../../docs/android_measurability.md).

## Android standalone producer

A build host uses the provider's standalone kit. Complete APK, manifest and
analysis_bundle are unchanged. The service owns authoritative receipt against
the registered Git repository. The pinned ioscoverage/android_materials package
contains wire readers and policy primitives only. storage/material_validation.py
translates errors and storage/android_build_proof.py verifies the producer's
profile, plugin-bound transforms, source packages and component ownership at
receipt. The offline refresh command is never called at registration. See
[provider and maintenance procedure](../../docs/android_packaging_cutover.md).

First registration, including recovered original materials, requires both
indexes at schema 2, chain 3 and scope 1. The service verifies the fixed core,
installation declaration, ordered transforms, compiler module/root and exact
SMAP owners. Historical read and exact replay retain their original evidence.
The common classification path grammar remains a pure function shared with the
wire package. Project policy and storage errors remain service responsibilities.
