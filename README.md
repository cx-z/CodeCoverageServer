# CodeCoverageServer

**English** | [简体中文](README.zh-CN.md)

CodeCoverageServer provides centralized Code Coverage Analysis for the CodeCoverageHub Runtime Code Coverage platform: iOS LLVM profiles and Android JaCoCo exec data, immutable Build / Run management, Web reports, and read-only report APIs.

It links coverage collected during Real-device Testing and Manual QA Testing to fixed Git changes for Incremental Code Coverage (Diff Coverage). Web reports and GitLab Merge Request Coverage consume server-verified Line-level Code Coverage; the server uses separate LLVM and JaCoCo analysis pipelines.

**The coverage ingestion, analysis, and reporting server for CodeCoverageHub.**

Part of [CodeCoverageHub](https://github.com/cx-z/CodeCoverageHub/blob/main/README.md), this service receives build artifacts and runtime coverage from iOS / LLVM and Android / JaCoCo, relates them to GitLab Merge Request changes, and serves Web reports and read-only report APIs. It currently targets macOS deployments and internal testing on trusted intranets.

Start with the [Hub integration guide](https://github.com/cx-z/CodeCoverageHub/blob/main/docs/getting-started.en.md) for the platform overview, or follow this page to deploy the server. Go service support is a future platform direction and is not implemented yet.

## Relationship to the other repositories

| Repository | Responsibility | Collaboration with this service |
| --- | --- | --- |
| [CodeCoverageHub](https://github.com/cx-z/CodeCoverageHub/blob/main/README.md) | Platform introduction, architecture, and integration navigation | Explains platform relationships; this repository owns server protocols and implementation |
| [LLVMCoverageKit](https://github.com/cx-z/LLVMCoverageKit/blob/main/README.md) | LLVM collection SDK currently targeting iOS | Uploads raw / indexed profile Runs; separate iOS build tooling registers Archive analysis artifacts |
| [JaCoCoCoverageKit](https://github.com/cx-z/JaCoCoCoverageKit/blob/main/README.md) | Android SDK, build tools, and analysis helper | Build tools register APKs and analysis materials, the SDK uploads exec Runs, and this server invokes a matching JaCoCo helper |
| [GitLabCoverageExtension](https://github.com/cx-z/GitLabCoverageExtension/blob/main/README.md) | Line coverage presentation in GitLab MR diffs | Reads validated coverage results from this service; performs no collection or analysis |

```mermaid
flowchart LR
    Build["Build tools<br/>Register Build and analysis artifacts"] --> Server["CodeCoverageServer"]
    IOS["LLVMCoverageKit<br/>iOS profile Run"] --> Server
    Android["JaCoCoCoverageKit<br/>Android exec Run"] --> Server
    Server --> Web["Web reports"]
    Server -->|"Read-only report API"| Extension["GitLabCoverageExtension"]
    Server -->|"Read-only MR lookup"| GitLab["GitLab"]
```

Host apps depend only on their SDK. This server deploys independently. Cycles, uploads, analysis, and Web reports work without the extension. Both mobile platforms can share one service and extension, but their application projects must be registered separately.

## Core workflow

1. Register the application repository, platform, and GitLab identity in ProjectRegistry.
2. A user signs in and submits a registered project's MR to create or reuse a test Cycle.
3. Build tools freeze source and artifact identities and register a Build in that Cycle.
4. The test package collects coverage; the user explicitly uploads Runs.
5. The server persists inputs, asynchronously selects the LLVM or JaCoCo pipeline, and publishes reports.
6. Web pages and the extension present evidence applicable to the current source or MR.

Each Build is analyzed independently; profile / exec data is never merged across Builds. Historical inheritance across Builds is decided by the server using source, compiler structure, and Git mapping evidence. Formal Build reports and current MR line projections use different comparison contexts. Coverage indicates code execution, not correct business behavior.

## First deployment

Obtain this repository, prepare Python / Git, and install the required analysis tools: compatible Xcode / LLVM for iOS, and a matching JDK and JaCoCo helper for Android. See [Deployment](docs/runtime_deployment.md) and the [Android protocol](docs/android_protocol.md) for dependencies and configuration.

Run from this repository:

```bash
cp config/server.example.json config/server.json
```

Edit `config/server.json` so `runtime_root` points outside the source repository. Relative paths resolve from this server's repository root; absolute paths are also supported. See [Path configuration](docs/paths.md). Here, `/absolute/coverage-runtime` represents your configured data directory:

```bash
mkdir -p /absolute/coverage-runtime/config
cp config/projects.example.json /absolute/coverage-runtime/config/projects.json
```

Fill in the actual project registry and configure read-only GitLab queries and noninteractive Git read access to application repositories. On first deployment, create an administrator while the service is stopped, then start it:

```bash
python3 manage_users.py create-admin --username <admin-name>
./start_coverage_server.sh
```

Open `http://127.0.0.1:8765/login/` and enter `/cycles/` after signing in. Devices and other computers must use the deployment machine's reachable intranet address. The startup script compiles, launches in the background, and checks readiness before returning. Stop with:

```bash
./stop_coverage_server.sh
```

A successful `/health` only proves reachability. Integration also requires correct project registration, valid analysis dependencies, matching Builds / Runs, and a successful report. Starting HTTP alone does not enable Android analysis.

## Configuration, credentials, and data

`config/server.json` is a Git-ignored deployment configuration. The real project registry, credentials, and all mutable data live in `runtime_root`:

```text
config/projects.json
config/android_analysis.json    # When using Android analysis
state/gitlab_api_token
state/operator_token
state/packaging_token
state/run_upload_token
instance/coverage.sqlite3
data/
analysis/
logs/retained/server.log
logs/retained/server-console.log
```

Browsers use platform account Sessions. Build tools use packaging credentials, SDKs carry only restricted Run credentials, and operator credentials retain administrative compatibility. Service credentials safely generated on first startup have `0600` permissions; GitLab credentials are provisioned separately by the operator. Never commit configuration, credentials, databases, profiles, logs, or report artifacts.

## Working with SDKs and the extension

- **iOS**: follow [LLVM SDK integration](https://github.com/cx-z/LLVMCoverageKit/blob/main/README.md) to prepare internal test packages and compatible `coveragectl` tooling. Build registration must succeed before distribution; SDK Run uploads do not replace Build artifact registration. See the [API](docs/api.md) for raw / indexed gzip uploads and strict receipt requirements.
- **Android**: follow [JaCoCo SDK integration](https://github.com/cx-z/JaCoCoCoverageKit/blob/main/README.md) to build the runtime AAR, build tools, and helper. Configure and verify this server's Android engine installation before registering and uploading actual data.
- **Extension**: follow the [extension guide](https://github.com/cx-z/GitLabCoverageExtension/blob/main/README.md) to configure a reachable service address and enable the required anonymous read-only report access on a trusted intranet. The extension requires compatible API v1 / MR resolver schema 2; GitLab credentials stay on the server.

Components release independently. SDK upload formats, helper identity, and extension report protocols must be compatible with the server; matching version numbers alone do not establish compatibility.

## Operations and diagnostics

The service performs safe cleanup at startup and every 24 hours, waiting for active analysis before processing related inputs. See [Runtime data lifecycle](docs/runtime_data_lifecycle.md) for retention and evidence rules. In particular, LLVM cleanup policies do not authorize deleting Android data.

Offline cleanup defaults to audit only; use `--apply` only while the server is stopped:

```bash
python3 cleanup_runtime_data.py
python3 cleanup_runtime_data.py --apply
```

While running, maintenance can be requested through an administrator Session or compatible operator endpoint. Read-only analysis CLI commands take an explicit runtime and immutable identities:

```bash
python3 analyze_cycle_latest.py --runtime-root /absolute/coverage-runtime --cycle-id <cycle-id>
```

Normal uploads trigger background analysis automatically; manual CLI invocation is unnecessary. Logs live under runtime `logs/retained/`; do not print credentials during diagnostics. Upgrades and rollbacks require consistent database and file backups, as described in the deployment guide.

## Documentation and development

| Goal | Documentation |
| --- | --- |
| Configuration, startup, credentials | [Deployment](docs/runtime_deployment.md), [paths](docs/paths.md) |
| Application registration and MR synchronization | [ProjectRegistry](docs/project_registry.md) |
| Daily testing and reports | [Daily workflow](docs/daily_workflow.md), [report presentation](docs/coverage_report_ui.md) |
| Interfaces and Android integration | [API](docs/api.md), [Android protocol](docs/android_protocol.md) |
| Operations and retention | [Runtime data lifecycle](docs/runtime_data_lifecycle.md) |
| AI or source maintenance | [Knowledge entry](knowledge/README.md), then the relevant routed modules |

Run tests and the publication check from the repository:

```bash
python3 -m unittest discover -s tests -t . -v
python3 scripts/check_public_repository.py
```

The publication check scans tracked and non-ignored untracked files and reports only relative paths and safe categories. It does not replace deployment, device collection, or component compatibility verification.

## License

[Apache License 2.0](LICENSE).
