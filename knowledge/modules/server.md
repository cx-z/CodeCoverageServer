# Server module

## Responsibility

Assemble dependencies, own HTTP/scheduler lifecycle, match stable routes, resolve immutable principals from Bearer or HttpOnly Session credentials, enforce role/scope with an optional anonymous read-only bypass for fixed report, Cycle MR-presentation and extension resolver routes, parse bounded requests, convert domain errors, and write structured diagnostics.

## Non-responsibility

No SQL, artifact persistence, LLVM, Git diff, cumulative mapping, page business-data access, or client-controlled command/path execution.

## Entry files and key types

- `ioscoverage/server/deployment.py`: strict source-side `config/server.json` loader; it owns the runtime-root pointer and the `anonymous_read` flag.
- `ioscoverage/server/termination.py`: main-thread TERM/INT intent installed before runtime acquisition or listener creation; signals only set intent during construction and teardown. HTTP `service_actions` observes intent at a serving safe-point.
- `ioscoverage/server/bootstrap.py`: `RuntimePaths`/ProjectRegistry dependency assembly, option parsing, `create_server`, `main`.
- `ioscoverage/server/mr_coverage_resolver.py`: read-only GitLab MR/Cycle/state/report/Build identity orchestration and versioned MR presentation orchestration. Schema 1 keeps the exact three-SHA gate; schema 2 verifies the page-selected version and delegates display-only line mapping to analysis. The extension entrypoint converts only request-owned non-strict summary/file descriptors to its existing `measurable:0` and null-percentage contract; Cycle summary/details retain the display ratio from the same immutable cache and presentation ID. Coverage reads accept opened, closed and merged MRs with validated refs; Cycle submission and repository synchronization retain their opened-only requirement. The Cycle-scoped read entrypoint discovers the latest registered MR version server-side and shares the same verification, projection and cache; it never updates Cycle/Build/Run or formal reports. Without a successful report, its Cycle-only `diff_only` branch issues a verified source snapshot with no coverage evidence; extension entrypoints retain their original report prerequisite.
- `ioscoverage/server/repository_sync.py`: server-owned serial worker for startup, periodic and requested MR source/target synchronization. It reads Cycle/MR identities, delegates bounded Git writes, and supplies missing-object Build repair without changing Cycle head or scheduling analysis. See `workflows/repository_sync.md`.
- `ioscoverage/server/config.py`: `ProbeConfig` (including `anonymous_read`, AccountStore, and packaging Token), deployment options, and protocol limits.
- `ioscoverage/server/analysis_display.py`: read-only Cycle/admin labels from live readiness, only after the engine has certified `input_readiness` for the whole independent pass. It never infers success from a Run receipt or scans engine evidence, and preserves durable state/errors, formal report identity and extension responses.
- `ioscoverage/server/http/server.py`: `ProbeHTTPServer`, analysis-worker, and cleanup-worker lifecycle.
- `ioscoverage/server/http/router.py`: `ProbeRequestHandler` and route matching.
- `auth.py`, `request.py`, `multipart.py`, `response.py`, `errors.py`, `request_logging.py`: cross-route HTTP concerns. `auth.py` resolves anonymous/operator/packaging/run_upload/web_user principals; an invalid Bearer never falls back to Cookie. `_authorize_read` keeps the fixed extension routes anonymous only when configured.
- `http/routes/runs.py` adds indexed format/metadata-SHA strict echoes while retaining raw responses. Format and source validation belong to storage. The Build and Run routes call `notify_persisted` after a successful input transaction that requested analysis. A notification failure is logged while the committed receipt is returned.
- `http/run_body.py`: Run-only identity/gzip exact-length decoder; bounded temporary-file output, one gzip member, no capability negotiation. Auth runs before decoding. Multipart receives the decoded stream and length; storage and SHA/idempotency remain based on raw profile bytes.
- `http/routes/`: resource-specific handlers, including account/admin routes and admin/operator maintenance conversion.
- `http/routes/pages.py`: keeps `/login/` and `/cycles/` as data-free shells, with Session-aware temporary redirects between authentication and workbench; machine Bearer credentials never open the workbench.
- `http/routes/integrations.py`: strict read-only MR resolver protocol conversion.
- `ioscoverage/server/logging.py`: redacted JSON-line logging.
  `server/log_retention.py` switches the structured writer and shell launcher
  console descriptors independently under `logs/retained/`. The 15-minute
  UTC bucket expiry and failure handling are defined in
  [the retention contract](../../docs/android_consumed_intermediates.md#failed-work-and-logs).

## Inputs, outputs, dependencies

Deployment `runtime_root` and external repository/tool configuration accept paths relative to this server repository, as well as existing absolute paths. `source_paths.py` is the shared base; cwd and the config file directory do not select it. See `docs/paths.md`.

Inputs are HTTP bytes plus the runtime root loaded from `config/server.json`. Outputs are unchanged JSON/HTML/redirect responses, durable storage calls, scheduler requests, and safe logs. Bootstrap loads projects once; HTTP cannot select repositories or GitLab endpoints.

SIGTERM and Control-C are deferred throughout construction and teardown. Startup cleanup finishes its protected operation before pending termination prevents workers from starting or HTTP serving. Partial constructor failures unwind every owner; teardown attempts all owners even if another fails. The listener may be discoverable during cleanup, but the deferred handlers are already installed. While serving, the HTTP loop observes termination intent at `service_actions`. Both signals enter the same coordinated server shutdown: stop cleanup, reject new analysis work, and terminate any active production analysis process group before joining the scheduler worker. The listener then closes, and cross-process runtime ownership is released only after the worker can no longer access runtime data. The `server_stopped` event is emitted only after successful owner shutdown. Failure to confirm termination is a bounded shutdown error and does not authorize releasing the runtime lock. A crash or SIGKILL is covered by the runtime-lock lease inherited by the surviving analysis execution. Cleanup waits can be cancelled before deletion; a quarantined deletion is joined to completion.

## Common changes and tests

Change routing only in `router.py`; page Session decisions in `routes/pages.py`; resource protocol conversion in the matching route file; principal resolution, Session same-origin checks, and anonymous-read bypass in `auth.py`; parsing/limits in request/multipart; lifecycle in server/bootstrap. Browser writes use Session plus exact Origin/Host. The MR resolver owns cross-read status precedence but delegates GitLab, SQLite, state, report integrity, and Build reads to their existing owners. Run `tests/server/`, `tests/web/`, and `tests/test_architecture.py`.

Android report/file reads preserve the existing fixed read-only policy: authenticated
packaging/run_upload principals are accepted by explicit user decision. Do not
infer a new read denial from their restricted write scope. Installed Android
analysis capability is reported only after operator helper SHA/source validation.

Android MR overview discovery contributes all completed independent references to
the bounded presentation cache key. Full selection and evidence loading run only
inside its existing shared cold-owner Future/semaphore; transient selection errors
use the same 15-second retry as degraded projections. This cache owns immutable
views only and is never a deletion authority for offline Android cleanup.
The same owner computes analysis-owned historical coordinate bounds before raw
loads; full load checks precede raw-index reduction. Bounds are local variables,
never retained on the resolver/store or reused by a later key, retry or eviction.
For fixed-reference formal, schema-2 resolution also defers external raw/fixed
verification from its local report-reference discovery to that same cold snapshot
owner. Warm refreshes do not repeat graph decoding before cache lookup. Schema 1
and direct report/file APIs retain complete validation; no separate proof cache
or persistent contract is introduced.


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

`POST /api/v1/cycles/<id>/mr-line-marks` applies the existing Web Session, admin/submitter and same-origin checks. `mr_coverage_resolver.py` resolves live MR refs and the latest evidence-bound Cycle presentation before validating the row action. `mr_mark_presentation.py` owns the overlay and binds the write to the observed version, evidence and SQLite revision. Revocation requires the displayed annotation UUID.

## User MCP channel

`server/mcp/transport.py` adapts Streamable HTTP on `/mcp` in the existing listener.
`sessions.py` owns bounded credential-bound session state under a lock;
`metrics.py` owns bounded aggregate counters. The server owns eight execution
slots. Framing, strict JSON, session lifecycle, per-request credential checks and
JSON-RPC conversion precede domain work. GET streams are intentionally 405;
standard JSON responses, initialization, discovery, calls and DELETE are supported.

`mcp/auth.py` constructs `RequestPrincipal(kind="mcp_user", scopes=...)` exclusively
for this boundary. It never extends machine/Session HTTP authorization.
`mcp/service.py` checks Cycle visibility before upstream/source/report reads, then
combines existing facts. `mcp_catalog.py` owns bounded SQL projections, and signed
cursors bind account/tool/filter and issued file/line presentation. Closed input
and output contracts are in `mcp/tools.py` and `output_contracts.py`.

`mr_line_mark_service.py` owns the shared Web/MCP payload/permission boundary;
resolver and storage retain source, evidence, observation and transaction duties.
MCP writes require both scopes. An exact concurrent active-mark replay can be
acknowledged under the same writer lock without changing stale data. File subset
counts come from `cycle_presentation_files` on the issued immutable snapshot.
Presentation reads retain Web's ordered annotation-observation/reconciliation;
MCP does not create Cycles or request/retry analysis.

`http/routes/mcp_tokens.py` exposes the Session-only management API and data-free
`/settings/mcp/` shell. The Cycle account area opens the shared API Key dialog,
with new credentials defaulting to no expiry. An active account may issue its own bounded tokens; admin
Sessions can revoke any token. Scope, expiry, disable/reset and revocation are
rechecked without a service restart. Exact API and client setup: `docs/mcp.md`.


MCP row detail uses `cycle_presentation_file_page` on an issued Cycle snapshot:
row metadata may be scanned for filtering/counting, while only the byte/record-
bounded page is projected. Lists and details share the same partial-count owner.
After a successful annotation transaction, expected refresh failures including
SQLite and analysis-state reads preserve the success receipt with null refreshed
identity; audit reflects the committed result.

The shared strict JSON reader bounds nesting at 64 containers and rejects invalid
Unicode, duplicate fields and every nonfinite number, including exponent overflow.
`/mcp` rejects unsupported routed methods with 405 before allocating protocol
state. Session-only credential listing signs account/view-bound continuation
positions and returns 1–100 records plus an optional next cursor.


SQLite startup now applies the additive v8 owner-history index before exposing
MCP Token listing. Personal pages seek the selected owner's rowid suffix in that
index; admin all-user pages retain global insertion order. Signed cursor format,
permissions and returned metadata remain compatible with v7-issued cursors.

## Final MR coordination

`repository_sync.py` discovers ended/reopened MR rounds. `mr_finalization.py`
coordinates existing scheduler pause/runtime ownership, fixed Git retention,
annotation restoration, fresh MR projection and archive-reference publication.
`mr_archive_reader.py` handles independent Cycle/MCP archive reads and the
strictly verified extension adapter; HTTP maps retired formal reads to 410.
Archive cold loads use the resolver's existing shared slots/Futures and bounded
immutable derived cache. MCP paging reads that snapshot without whole-archive
copies; response adapters copy only their exposed fields/selected detail. Extension
details enforce current-round ownership for both archives and issued live caches,
including reopening with unchanged refs/version. Cycle/MCP history remains readable.
Current-round Build registration accepts a separate `round_confirmation` text
envelope; immutable manifests and SDK Run schemas are unchanged.

Final MR lifecycle is owned by the serial repository worker: startup/periodic
scans resume existing archive retirement before remote lookup, and newly published
archives retire in the same sweep. `MRFinalizer` preserves stopped failure audit,
uses explicit unknown/null when coverage cannot validate, and never invents a
successful generation. Authorized report/file/projection/mark/extension handlers
and authenticated MCP tool execution share `RuntimeReaderGate`; account/login,
health and upload transport parsing do not. Upload/register commit remains guarded
and rechecks cutoff. Socket I/O has a 30-second idle timeout; five-second reader
admission/drain deadlines return a retryable busy error or abort maintenance,
respectively. A drain timeout resumes the scheduler and never bypasses real readers.
Registered Git repair runs outside the coverage lease. Guarded lifecycle work exposes a thread-safe
event so shutdown retains ownership until publication/deletion finishes. Archive
responses and MCP summaries distinguish actual verified retirement from archival.
Protocol: [final MR archives](../../docs/mr_final_archive.md).

`http/routes/capabilities.py` advertises Android
`run_aggregation_contract: android-run-aggregation/1` to packaging/operator callers,
independently of installed analyzer availability. Authorization and public health
remain unchanged. Android optional schema-2 aggregation uses existing Run upload,
strict format/metadata echoes and transactional scheduler wakeup; validation belongs
to storage, never the HTTP handler. See `docs/android_protocol.md`.

## Deployment platform selection

`deployment.py` accepts strict schema 2 with a nonempty explicit platform list;
schema 1 retains macOS legacy initialization. `platforms.py` owns implemented/OS
selection and registry consistency. Linux rejects iOS even through schema 1; Go
and unknown OSes reject. Bootstrap performs read-only checks before runtime writes
and exposes `--config` / `--check-config`. `server/platform_dependencies.py` prepares
only selected dependencies; schema 2 validates LLVM tools or Java 21/helper identity
and executability. The fixed frozenset is injected into storage and the process
adapter. No packaging execution/API is added. See [deployment](../../docs/platform_deployment.md).

## Memory observation

The optional strict deployment section and server-owned collector lifecycle are documented in [memory](memory.md). `/admin/memory/` and `/api/v1/admin/memory` require an administrator Web Session, including downloads and same-origin diagnostic writes; anonymous report access and operator compatibility do not apply.

`http/routes/source_scope.py` accepts packaging/operator-only fixed scope JSON
at `POST /api/v1/cycles/<id>/source-scope`; Run credentials are rejected. Strict
bounded JSON precedes storage validation. Capabilities advertises the independent
`source_scope_contract` version; model-only intake never starts Gradle or analysis.
[Protocol](../../docs/android_measurability.md).
