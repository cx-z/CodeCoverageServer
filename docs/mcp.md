# MCP channel

The coverage service exposes all nine first-phase tools at `/mcp` in its existing
process. No separate analysis worker, runtime root, SDK update or machine token
is required. The channel uses Streamable HTTP with JSON responses. GET event
streams, Resources, Prompts, sampling and server push are not offered.

## Create and manage a token

1. Log in at `/login/`, open `/cycles/`, then click **API Key** next to your account.
2. In the dialog, click **New API Key**. A name is optional; expiry defaults to
   **Never**. Every key has `mcp_read`. Enable **Allow line annotations** only if
   the client also needs `mcp_line_mark`.
3. Copy the new token immediately. It is displayed once and is never saved in
   browser storage. Store it in the client's secret settings or environment.
4. Revoke keys in the dialog. Administrators can select **Show all users’ keys**
   and revoke another user’s credential. Closing the dialog clears any displayed
   secret. The legacy `/settings/mcp/` URL opens the same dialog.

Every active developer/admin may create tokens for their own account. A token
never grants access to another developer's unsubmitted Cycle. Disabling an
account or resetting its password revokes its tokens permanently, even if the
account is subsequently reactivated. Expiry and revocation are checked on each
request, including requests in an already initialized MCP session. There is a
limit of 50 active tokens per user. Machine credentials and Web Cookies cannot
be used to authenticate `/mcp`; MCP credentials cannot access legacy HTTP routes.

The Session-only JSON management API is:

- `GET /api/v1/auth/mcp-tokens` lists one page of the current user's safe metadata.
  Optional `limit` is 1–100 (default 50). Pass `next_cursor` as `cursor` to continue.
  Cursors bind the account and owner/all-user view; page size may change.
  Records are newest insertion first. Revoked and expired history is retained.
  Personal pages use the v8 owner-history index, including the rowid cursor bound,
  so finding a small personal page does not scan other users’ token history.
  The modal replaces one page at a time using Previous/Next, keeping its DOM bounded.
- Administrators may use `GET /api/v1/auth/mcp-tokens?all=true`, with the same
  paging parameters. Each record includes its owner's username, so rendering
  does not require downloading the complete account inventory.
- `POST /api/v1/auth/mcp-tokens` accepts exactly `label`, `scopes` and optional
  `expires_at` (future ISO time with explicit numeric timezone, such as `+00:00`). `mcp_read` is mandatory.
- `POST /api/v1/auth/mcp-tokens/<id>/revoke` accepts `{}`. The ID is the listed
  irreversible credential identifier, not the original secret.

Management writes require the HttpOnly Web Session, JSON and an exact same-origin
Origin/Host match. MCP itself cannot create credentials or expand its scopes.

## Configure a client

Configure a remote **Streamable HTTP** server URL, for example
`http://localhost:8765/mcp`, and set an `Authorization: Bearer <token>` header.
Use the service address appropriate for your deployment; do not paste credentials
into URLs, source files or issue reports. Client-specific configuration formats
and environment substitution differ.

A complete Python client example (Python 3.10+, `pip install 'mcp>=1.20,<2'`):

```python
import asyncio
import os
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

async def main():
    async with httpx.AsyncClient(headers={
        "Authorization": "Bearer " + os.environ["CODECOVERAGE_MCP_TOKEN"]
    }, timeout=60) as http:
        async with streamable_http_client(
            os.environ.get("CODECOVERAGE_MCP_URL", "http://localhost:8765/mcp"),
            http_client=http,
        ) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                print(await session.list_tools())
                print(await session.call_tool("get_capabilities", {}))

asyncio.run(main())
```

The server negotiates `2025-11-25`, `2025-06-18` or `2025-03-26`. Subsequent
requests must carry the returned `Mcp-Session-Id` and negotiated
`MCP-Protocol-Version`. POST Accept must include both `application/json` and
`text/event-stream`. Unsupported methods such as PATCH receive 405 without allocating a session or
executing a tool. Sessions are bound to the exact credential, expire after
one idle hour, and may be terminated by DELETE. Reinitialize after an expired
session. Ordinary SDKs handle these headers and initialization notifications.

## Tools and workflow

Every result contains `schema_version`, `source`, `cycle_id`, `generated_at`,
`warnings`, `message`, `data` and `error`. `generated_at` dates the response, not
coverage evidence. Successful `error.code` is empty. Tool discovery publishes
closed input and per-tool output JSON Schemas; the implementation lives in
`ioscoverage/server/mcp/tools.py` and `output_contracts.py`.

| Tool | Inputs and purpose |
| --- | --- |
| `get_capabilities` | No inputs. Account scopes, permitted operations, iOS/LLVM and Android/JaCoCo receipt/analysis support and limits. Android analysis requires a valid installed helper. |
| `list_cycles` | Optional `project`, `mr_iid` (numeric string), `status` (`active`/`archived`), `updated_after`, `updated_before` (ISO timestamps with explicit numeric timezone), `limit`, `cursor`. Visibility and filters precede pagination. |
| `resolve_mr` | `mr_url` must resolve through the trusted registry. Returns MR refs/page version and a visible existing Cycle, or stable not-found/not-open/refs-not-ready/no-Cycle states. Never creates/submits a Cycle. |
| `get_coverage_summary` | `cycle_id`. Current MR projection, separate formal Build report, evidence time, current MR head Build match, persisted Cycle head, analysis status and Web links. |
| `list_coverage_files` | `cycle_id`, optional `presentation_id`, `state`, `limit`, `cursor`. Returns `page_version`, `presentation_id` and opaque `file_id`s with file counts. Always bind subsequent reads to these identities. |
| `get_file_coverage` | `cycle_id`, `page_version`, `presentation_id`, `file_id`, optional `state`, `limit`, `cursor`. Changed new-side source, base state, partial/manual subsets, source availability, regions/instructions and available Build/input/export provenance. |
| `get_analysis_status` | `cycle_id`. Durable `idle/queued/running/succeeded/failed`, separate `display_status`, current input readiness, generations, stable error code/stage, retained-success reference and next action. |
| `get_build_run_status` | `cycle_id`, optional `build_id`, `limit`, `cursor`. A combined ordered inventory of `kind=build/run` records including pending unknown-Build Runs; package readiness, eligible Runs, head match and diagnostic reasons. Receipt alone never certifies incorporation into a report; line evidence is authoritative. |
| `set_line_unreachable` | `action=mark/revoke`, `cycle_id`, `page_version`, `presentation_id`, `file_id`, `line`. Revoke additionally requires the current row's `annotation_id`. Returns UUID, action result and refreshed presentation identity. |

A normal conversation starts with capabilities and either Cycle listing or MR
resolution, then summary → files → file details. Pages default to 50 and accept
1–100 records. Pass `next_cursor` unchanged with the same account, tool, filters
and presentation; page size may be lowered. Cursors are signed and cannot be
reused across tools/users/filters. Cycle/inventory keysets are live enumerations;
file/line pages bind an immutable presentation. Refresh after presentation expiry.

File/line `state` filters accept `covered`, `uncovered`, `partially_covered`,
`not_measurable`, `unknown` and `marked_unreachable`. The latter two red subsets
(`partially_covered`, `marked_unreachable`) remain included by `uncovered`.
They never reduce its total or the denominator. No successful formal report
means `formal_report=null`; source-only `diff_only` percentages remain null.
Formal percentages describe the fixed Build diff, while MR percentages describe
the current projection. A failed attempt retains the prior successful report.
Source-only red rows do not prove compiler measurement or annotation eligibility.
File-list and detail descriptors derive their partial count from the same issued
snapshot. Line paging scans immutable row metadata to count/filter, but only the
selected page (plus at most one byte-budget candidate) is projected; unselected
source and nested evidence are never deep-copied into each request.

`source_status` distinguishes available/truncated/unavailable source.
`measurement_status` distinguishes measurement proof, explicit nonmeasurement
and unknown measurement. `evidence_origin` describes the exposed proof family;
`coverage_source` retains current/historical/none classification. Available
Build-export evidence carries Build/Git/input/export identities; some verified
measurement decisions expose eligibility without detailed producer provenance.
Missing producer fields are not proof of a Build, a hit, or absence of measurement.

Input JSON nesting is limited to 64 containers. Duplicate fields, nonfinite
numbers (including overflowing exponent notation) and invalid Unicode such as
lone surrogates are rejected before request IDs can reach response encoding.
The same parser protects key-management bodies (4 KiB maximum).

Limits: 64 KiB requests, 512 KiB complete responses (including text and structured
copies), 100 KiB page data, 4096 UTF-8 bytes of source per row, 16 regions per row
and 8192 bytes per row's returned source/evidence projection. Truncation is
explicit; no truncated field may be interpreted as complete evidence. Existing
resolver source/file limits still apply. Eight tool calls may execute concurrently;
additional calls receive retryable `server_busy`. Session count is bounded to 1024.

## Explicit user-directed annotation

For example, the user says: “Mark the current MR's File.swift line 27 as manually
unreachable.” The client must locate that row through summary/files/detail, verify
its returned identity and `can_mark_unreachable`, then send ONE `mark` request.
The client must not infer unreachable lines or batch markings on its own.

The server independently enforces submitter/admin permission, both scopes, live
MR refs, presentation/file/new-side identity, readable source, applicable measured
misses and absence of complete or partial hits. Web and MCP use the same domain
service and SQLite transaction. An exact same-actor/same-presentation/same-evidence
active-mark replay acknowledges the same UUID, including concurrent copies; it
never revives a revoked/invalidated mark. Revoke uses the UUID returned by the
current detail to avoid revoking a later replacement. MR edits/deletions retain
the existing permanent invalidation and unchanged-line/rename tracking rules.

After success use the refreshed identity, or re-read summary/files/detail. If the
write committed but refresh became unavailable, success includes
`refresh_required=true` and null presentation identity. Refresh reads; do not
repeat the mutation to obtain an identity. Database and analysis-state errors
during that post-commit refresh preserve the successful receipt and success audit.

## Errors, diagnostics and deployment

Protocol/parameter errors use JSON-RPC errors. Business failures use
`isError=true` plus the stable `error` object. Common codes include
`invalid_fields`, `cycle_not_found`, `project_not_registered`, `mr_not_found`,
`report_not_available`, `presentation_expired`, `line_not_markable`,
`insufficient_scope` and `upstream_unavailable`. Authentication failure is HTTP
401 `invalid_token`; unknown/expired sessions are HTTP 404. A stale presentation
must be refreshed before another write; never automatically retry a write.

Structured events record request/tool/user/Cycle/result/time, page truncation,
aggregate per-tool counts/errors/duration and mark outcome counts. Mark events
also record action and issued presentation/file/line/annotation identities.
Authorization, raw credentials, source bodies and artifact paths are excluded.

Use the existing start/stop scripts and runtime pointer. SQLite v7 added
`mcp_tokens`; v8 adds only the owner-history index. Token rows, rowids and
coverage evidence are not rewritten, so existing signed page cursors survive. Stop service
writes and retain a consistent DB/config/data/analysis snapshot before upgrading.
Rollback to code supporting an older database version requires restoring its
matching pre-upgrade snapshot; retain newer
inputs separately. The MCP runtime itself adds no persistent session cache.
Presentation reads share Web's ordered annotation-observation/reconciliation;
they do not create Cycles, alter Build/Run data, advance analysis or schedule work.

Tests: `tests/server/test_mcp_*.py`. Run standard SDK acceptance by setting
`MCP_SDK_PYTHON` to a Python environment with `mcp>=1.20,<2` and running
`python3 -m unittest tests.server.test_mcp_sdk`. Other tests require only the
existing service/test toolchain and temporary local HTTP ports.

## Final MR archives

`get_coverage_summary` accepts optional `round_number`; its result distinguishes
`lifecycle`, `round_number`, `archive_id`, `archived_at` and safe `archives` links.
Archived `formal_report` is null; file/line tools accept the issued archive
presentation ID after reopening. These reads use existing visibility checks and
require no GitLab/Git/analyzer availability. Archived marks/retries are rejected.
See [final archive contract](mr_final_archive.md).

Archived `get_coverage_summary` responses include `retirement_status` and
`final_outcome`. Retirement is automatic; `complete` requires actual remaining-file
verification. `verification_pending` identifies a legacy all-deleted ledger still
awaiting scope proof. Coverage-unavailable final archives keep report/ratio null
and unknown rows; accepted failure audit does not fabricate analysis success.
Tool calls and HTTP responses drain before archive dependency deletion.

Android file-level exclusions may additionally carry the optional stable
`proof_kind`: `file_rule`, `component_model`, or `project_declaration`. MCP preserves
this bounded provenance alongside `reason`; legacy, iOS and frozen archive rows
without a proof do not receive an invented value. The discovery and runtime LINE
output schemas use the same optional enum.
