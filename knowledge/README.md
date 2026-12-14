# iOS Coverage Platform server knowledge entry

This is the mandatory first read for engineering work. It routes an agent to a small, relevant slice of the codebase; protocol details remain in `docs/api.md`, and current code remains the final source of truth.

## Product purpose

The server receives immutable iOS Build artifacts and user-triggered raw/indexed profile Runs for registered projects. It analyzes each Build independently, intersects the current Build with its fixed Git diff, and conservatively inherits unchanged historical region hits.

## Core concepts

- **ProjectRegistry**: immutable mapping from Cycle.project to repository, GitLab project, Bundle ID allowlist, and compiler repository directory-name allowlist.
- **Cycle**: one registered-project MR testing lifetime. `base_sha` is initial audit data; `head_sha` selects the current requirement commit.
- **Build**: one immutable package identity: Git snapshot, coverage binary, dSYM, UUIDs, sizes, and hashes.
- **Run**: one immutable raw snapshot or indexed aggregate upload object tied to its original Cycle and Build. Aggregation provenance does not create source Run rows or prove source/payload equivalence.
- **current Build**: the latest ready Build whose `git_sha` equals the Cycle `head_sha`.
- **analysis generation**: durable scheduling state. New analyzable input requests a newer generation; the last successful report remains available on failure.
- **retained Build evidence**: completion-protected binding from incorporated Runs and validated artifacts to one same-Build merged profile and LLVM export, allowing safe raw-input compaction.

## Data flow

```text
platform Session -> MR URL -> GitLab read-only MR lookup -> shared Cycle + submitter relation
packaging Mac -> Build manifest + Mach-O/dSYM -> storage
iOS/Android Run upload -> multipart -> storage commits input + generation -> HTTP wakes scheduler
scheduler -> process-isolated Cycle orchestrator
  -> per-Build LLVM export
  -> current fixed Git diff
  -> cross-Build source-region accumulation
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
- Account login/registration: `/login/`; authenticated Cycle workbench: `/cycles/`; report: `/cycles/<cycle_id>`; admin account management: `/admin/users/`
- Initial admin: `python3 manage_users.py create-admin --username <name>` while the service is stopped
- Diagnostic analysis only: the four root `analyze_*.py` compatibility commands
- Runtime cleanup: automatic at startup and every 24 hours; admin Session or operator POST `/api/v1/maintenance/cleanup`; offline CLI remains dry-run by default
- User workflow: `docs/daily_workflow.md`
- HTTP contract: `docs/api.md`

## Read-next routing

| Task | Read next |
| --- | --- |
| Service startup, HTTP route, auth, multipart, error or logging | `modules/server.md`, then the relevant workflow |
| Accounts, Sessions, packaging scope or user-Cycle visibility | `modules/server.md`, `modules/storage.md`, `workflows/cycle_creation.md`; exact matrix in `docs/api.md` |
| Current MR manual unreachable marks | `workflows/coverage_report.md`, `workflows/repository_sync.md`, `modules/storage.md`, `modules/server.md`, `modules/web.md` |
| Browser list/report/probe page | `modules/web.md`, `workflows/coverage_report.md` |
| Indexed Run provenance, gzip transport or strict receipt echoes | `workflows/run_upload.md`, `modules/storage.md`, `modules/server.md` |
| Cycle/Build/Run persistence, SQLite or file integrity | `modules/storage.md`, relevant workflow |
| LLVM, diff, cumulative mapping or orchestration | `modules/analysis.md`, `workflows/automatic_analysis.md` |
| Git, GitLab or Xcode validation | `modules/integrations.md` and the calling workflow |
| MR commits missing locally / automatic source-target synchronization | `modules/integrations.md`, `workflows/repository_sync.md` |
| CLI or startup script | `modules/tools.md` |
| Runtime growth, retained evidence, or cleanup | `modules/storage.md`, `modules/analysis.md`, `workflows/runtime_cleanup.md` |
| Public repository safety or release-candidate scan | `modules/tools.md`, `invariants.md` |
| Unsure where a symptom belongs | `code_map.md` |

## Android P1/P2 entry

Mixed registry schema 2 and immutable Android Build/Run receipt are implemented. P2 adds the production build exporter, independent runtime AAR and installed same-Build JaCoCo analyzer. Route platform/DB/registration/upload questions to storage/server workflows; formal analysis to modules/analysis.md; exact contracts to docs/android_protocol.md. Missing/invalid helper installations remain explicitly unavailable. Stage acceptance is recorded in the platform tasks development status; P1 alone does not deliver SDK/reporting, and P3 history now uses independent Build completions, compiler slices and the shared MR projector; final P4 acceptance remains separate.
