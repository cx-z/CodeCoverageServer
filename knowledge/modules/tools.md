# Tools and CLI module

## Responsibility

Expose stable operator commands while keeping implementation in the package.

`ioscoverage/source_paths.py` owns this repository root and relative operator configuration. The start script launches `server.py` relative to its fixed checkout cwd; exact native argv plus real cwd remain the stop authority. See `docs/paths.md` for relocation, legacy startup recovery and external-tool configuration.

- Root `server.py` delegates to `ioscoverage.server.bootstrap`; service startup reads `config/server.json` and takes no runtime-root argument.
- Root `analyze_*.py` delegates to the matching `ioscoverage.cli` module.
- Root `cleanup_runtime_data.py` delegates to the offline lifecycle CLI. It reads `runtime_root` from the default or explicit `--config` deployment JSON, defaults to dry-run, and requires a stopped server for `--apply`. The running service exposes admin/operator maintenance GET/POST for status and immediate asynchronous cleanup.
- Root `compress_ios_macho.py` delegates to `cli.compress_ios_macho` and `lifecycle.macho_compression`. It requires exact Cycle/Build IDs, defaults to dry-run, and supports `--apply` / `--restore`. Even dry-run holds the exclusive runtime lock; it cannot run against the active server. Only the selected ready iOS binary in an active round can change filesystem representation, after manifest/DB/full-byte proof. No database, profile, archive, backup, scheduler or retirement mutation. See `docs/ios_macho_compression.md`.
- Root `manage_users.py` delegates to `ioscoverage.cli.manage_users`; optional `--config` selects the service instance, and `create-admin --username` reads two hidden password prompts, never accepts a password argument, and never prints password storage material.
- Root `start_coverage_server.sh` delegates to `scripts/start_coverage_server.sh` and is the zero-argument daily entry. It force-compiles server Python sources and preflights the actual structured and console buckets and their aliases before stopping an existing instance, then starts the current source in an independent session/process group with detached stdin/stdout/stderr. It waits up to 60 seconds for its own child to own port 8765 and answer a proxy-bypassed local health request before returning success. Process inspection uses bounded subprocess timeouts; optional LAN URL discovery is also bounded. Compilation/configuration/log-open failure leaves the old service untouched. The shell launcher captures stdout/stderr through the active alias `<runtime_root>/logs/retained/server-console.log`. Structured logging has its own active alias in the same directory. Historical buckets carry an epoch suffix and expire under the documented age policy. Early exit fails startup; readiness timeout reports the still-background PID without forcibly interrupting startup cleanup.
- Root `stop_coverage_server.sh` delegates to `scripts/stop_coverage_server.py`: inspect the fixed daily port 8765, read exact Darwin KERN_PROCARGS2 argv boundaries (never shell-split ps display text), require a Python executable and a narrow option allowlist before this checkout’s exact `server.py` (cwd-aware for relative invocations), read `ps` birth/command fields under `LC_ALL=C` so terminal date localization cannot shift command parsing, recheck that identity, send SIGTERM once and wait up to 60 seconds. Attached/combined execution options and unknown interpreter flags fail closed; native argument inspection errors also refuse signalling. An unrelated listener is refused. No listener is an idempotent success; timeout never sends SIGKILL or deletes runtime locks. Alternate-port diagnostic services are outside these daily scripts.
- `ioscoverage/cli/` owns argument parsing, exit codes, JSON presentation and diagnostic deployment binding via `analysis_configuration.py`; every analyzer accepts `--runtime-root` plus immutable IDs, with optional matching `--config`.
- `scripts/check_public_repository.py` owns the pre-publication scan of tracked and non-ignored untracked files. It reports only relative paths and finding categories.

## Non-responsibility

Wrappers do not implement HTTP, persistence, LLVM, diff, or cumulative behavior and do not modify `sys.path`. CLI arguments remain restricted identities, never arbitrary repository, artifact, command, or output paths.

Use `tests/test_server_control.py` for compile-before-stop, ownership and graceful-stop safety; `tests/test_architecture.py` for import/help/path compatibility, `tests/test_public_repository_check.py` for publication safety, `tests/lifecycle/` for cleanup safety, and the matching analyzer tests for behavior.

## Platform deployment entrypoints

`server.py --config <private-json> --check-config` performs read-only deployment,
registry and selected-engine checks. The macOS launch/stop shell entries reject
other OSes before Darwin calls. Linux uses `deploy/systemd/coverage-server.service`
and its environment example: foreground Python, preflight, TERM to the owner,
bounded stop wait, no automatic SIGKILL or restart. `python3 -m
scripts.check_platform_deployment` checks example/structural policy only; it is
not systemd or Linux host acceptance. `docs/platform_deployment.md` owns platform
configuration, dependencies, independent same-host packaging and rollback.

All four operational CLIs (`manage_users`, `cleanup_runtime_data`,
`manage_mr_round`, `compress_ios_macho`) accept optional `--config` through the
same deployment parser. Explicit configuration never falls back; omission keeps
the repository default. User and round subcommands accept the option before or
after the action. Cleanup modes and exact round/Mach-O maintenance retain their
existing selected-runtime lock, audit-plan and immutable evidence requirements.

## Memory operations

`memory_monitor.py` delegates to `cli.memory_monitor`: selected `--config`, read-only status/list/detail and streaming JSON/CSV/offline HTML exports, plus an explicitly expiring local-owner diagnostic for an existing task. It never prepares platform dependencies, creates a missing catalog or obtains the business lock. [Guide](../../docs/memory_monitoring.md).

`migrate_android_measurability.py` is a thin offline plan/apply/verify command.
The operations package owns legacy evidence conversion and runtime lease; normal
HTTP/readers/analyzers never import it. Apply backs up consistent DB/config/state,
publishes new evidence through production writers and switches durable generations;
verify completes the startup marker. Paired source/reference backup and isolation
restore are operational prerequisites. [Runbook](../../docs/android_measurability.md).

Provider-only scripts/vendor_android_materials.py pins the standalone source
distribution. Offline refresh_android_materials.py validates active Android
inputs and appends matching classification references under the runtime lock.
Neither tool is a worker or startup dependency. See the
[maintenance procedure](../../docs/android_packaging_cutover.md).

Refresh enumerates published heads separately for every Cycle with a live Android
round, including model-only keys. It compares the entire publication set and
reads back through production discovery. The provider checks vendored sources
against the trusted SDK with `--source` before release.
