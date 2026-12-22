# CodeCoverageServer knowledge entry

This is the mandatory first read for engineering work. It routes an agent to a small, relevant slice of the codebase; protocol details remain in `docs/api.md`, and current code remains the final source of truth.

## Product purpose

The shared Python/SQLite server in [CodeCoverageHub](https://github.com/cx-z/CodeCoverageHub) receives immutable Builds and user-triggered Runs from registered iOS / LLVM and Android / JaCoCo projects. iOS uses Mach-O/dSYM and raw/indexed profiles; Android uses APK/source/class analysis bundles and exec data. Trusted project configuration selects separate analysis pipelines. Each Build is analyzed independently against fixed Git identities; historical inheritance requires platform-specific source/compiler evidence. Web reports and read-only GitLab extension APIs share these results. Go is not implemented. Android requires a valid installed helper; source support does not establish deployment or universal device acceptance.

## Core concepts

- **ProjectRegistry**: immutable mapping from Cycle.project to platform/engine, repository and GitLab project, with iOS Bundle ID/compiler-directory allowlists or an Android application ID allowlist.
- **Cycle**: one registered-project MR testing lifetime. `base_sha` is initial audit data; `head_sha` selects the current requirement commit.
- **Build**: one immutable platform-specific package identity: fixed Git snapshot and artifact sizes/hashes; iOS coverage binaries/dSYM/UUIDs or Android APK, source/class bundle and variant.
- **Run**: one immutable upload object tied to its original Cycle and Build: an iOS raw snapshot/indexed aggregate or Android exec snapshot. Aggregation provenance does not create source Run rows or prove source/payload equivalence.
- **current Build**: the latest ready Build whose `git_sha` equals the Cycle `head_sha`.
- **analysis generation**: durable scheduling state. New analyzable input requests a newer generation; the last successful report remains available on failure.
- **retained Build evidence (LLVM)**: completion-protected binding from incorporated Runs and validated artifacts to one same-Build merged profile and LLVM export, allowing safe raw-input compaction.

## Data flow

```text
platform Session -> MR URL -> GitLab read-only MR lookup -> shared Cycle + submitter relation
build tools -> Build manifest + iOS Mach-O/dSYM or Android APK/analysis bundle -> storage
iOS/Android Run upload -> multipart -> storage commits input + generation -> HTTP wakes scheduler
scheduler -> process-isolated Cycle orchestrator
  -> trusted platform dispatch: per-Build LLVM export or installed JaCoCo helper
  -> fixed Git diff + platform-specific source/compiler proof
  -> conservative cross-Build evidence inheritance (never cross-Build profile/exec merge)
  -> immutable analysis result
browser -> Session-scoped Cycle APIs / anonymous-read report APIs -> latest successful result
```

## Top-level modules

```text
root compatibility commands
  -> ioscoverage.cli / ioscoverage.server.bootstrap
RuntimePaths + ProjectRegistry -> mutable paths and trusted project contexts
ioscoverage.server.http -> storage facades, analysis scheduler, integrations, web pages
ioscoverage.analysis -> storage snapshots + fixed Git/Xcode integrations
ioscoverage.web -> templates/static assets only; no database or token access
<runtime_root>/{config,state,instance,data,analysis,logs} -> never source packages
```

See [architecture](architecture.md) for allowed dependencies and [invariants](invariants.md) before changing shared contracts.

## Daily entry points

- Start/diagnose service: configure `config/server.json`, then run `./start_coverage_server.sh` (force-compile then restart in background and wait for readiness); stop with `./stop_coverage_server.sh`; use `python3 server.py --help` for options
- MCP access: `/mcp`; Session-only user Token manager `/settings/mcp/`; client/tool contract: `docs/mcp.md`
- Account login/registration: `/login/`; authenticated Cycle workbench: `/cycles/`; report: `/cycles/<cycle_id>`; admin account management: `/admin/users/`
- Initial admin: `python3 manage_users.py [--config <same-deployment-json>] create-admin --username <name>` while the service is stopped
- Diagnostic analysis only: the four root `analyze_*.py` compatibility commands
- Runtime cleanup: automatic at startup and every 24 hours; admin Session or operator POST `/api/v1/maintenance/cleanup`; offline CLI remains dry-run by default
- User workflow: `docs/daily_workflow.md`
- HTTP contract: `docs/api.md`

## Read-next routing

| Task | Read next |
| --- | --- |
| MCP tools, user tokens, strict schemas, paging or line marks | `modules/server.md`, `modules/storage.md`, `workflows/coverage_report.md`; exact contract in `docs/mcp.md` |
| macOS/Linux platform selection, dependency preflight or same-host independent packaging | `modules/server.md`, `modules/analysis.md`, `modules/tools.md`; operator guide `docs/platform_deployment.md` |
| Memory peaks, collector, diagnostics, quotas, admin memory view | `modules/memory.md`, `modules/analysis.md`, `workflows/automatic_analysis.md`, `workflows/coverage_report.md`; operator guide `docs/memory_monitoring.md` |
| Service startup, HTTP route, auth, multipart, error or logging | `modules/server.md`, then the relevant workflow |
| Accounts, Sessions, packaging scope or user-Cycle visibility | `modules/server.md`, `modules/storage.md`, `workflows/cycle_creation.md`; exact matrix in `docs/api.md` |
| Current MR manual unreachable marks | `workflows/coverage_report.md`, `workflows/repository_sync.md`, `modules/storage.md`, `modules/server.md`, `modules/web.md` |
| Browser list/report/probe page | `modules/web.md`, `workflows/coverage_report.md` |
| Indexed Run provenance, gzip transport or strict receipt echoes | `workflows/run_upload.md`, `modules/storage.md`, `modules/server.md` |
| Cycle/Build/Run persistence, SQLite or file integrity | `modules/storage.md`, relevant workflow |
| LLVM / JaCoCo, diff, cumulative mapping or orchestration | `modules/analysis.md`, `workflows/automatic_analysis.md` |
| Git, GitLab or Xcode validation | `modules/integrations.md` and the calling workflow |
| MR commits missing locally / automatic source-target synchronization | `modules/integrations.md`, `workflows/repository_sync.md` |
| CLI or startup script | `modules/tools.md` |
| Ended MR archives, testing rounds, replay or automatic retirement | `modules/storage.md`, `workflows/coverage_report.md`, `workflows/runtime_cleanup.md`; contract `docs/mr_final_archive.md` |
| Runtime growth, retained evidence, or cleanup | `modules/storage.md`, `modules/analysis.md`, `workflows/runtime_cleanup.md` |
| Public repository safety or release-candidate scan | `modules/tools.md`, `invariants.md` |
| Unsure where a symptom belongs | `code_map.md` |

## Android implementation and support boundary

Registry schema 2, immutable Android Build/Run receipt, the build exporter, independent runtime AAR, same-Build JaCoCo analysis, compiler-proven history and MR line projection are implemented. Current SDK scope is internal main-process Coverage Debug (Kotlin and Java); Release / R8, Native, secondary processes and dynamic code are unsupported. Route platform/DB/registration/upload questions to storage/server workflows; analysis/history to `modules/analysis.md`; exact contracts to [Android protocol](../docs/android_protocol.md). Missing/invalid helper installations remain explicitly unavailable. AAR distribution, real deployment, host compatibility and resource/device acceptance must be established separately; historical phase records do not prove those states for a new installation.
