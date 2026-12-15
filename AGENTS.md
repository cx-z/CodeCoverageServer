# CodeCoverageServer agent routing

The shared Python/SQLite server in [CodeCoverageHub](https://github.com/cx-z/CodeCoverageHub) owns iOS / LLVM and Android / JaCoCo ingestion, platform-specific analysis, Git diff mapping, Web reports and read-only extension APIs. Follow the local knowledge routes below; Go is not implemented.

- Start every task by reading `knowledge/README.md`.
- Follow its routing table and read only the relevant module and workflow documents.
- Current code is the final source of truth. If knowledge and code disagree, verify the code and update the knowledge base.
- Changes to module ownership, paths, invariants, or call chains must update the corresponding knowledge documents.
- Do not add one-off test results, Cycle IDs, Build IDs, IP addresses, session notes, or development-stage records to `knowledge/`.
- Source/configuration paths are relative to this Git repository root, never cwd or a named platform parent; read `docs/paths.md` before changing path semantics. Runtime result references are relative to `analysis/`; preserve legacy evidence and integrity checks.
- Before preparing a public change, run `python3 scripts/check_public_repository.py`; never add runtime configuration, credentials, profiles, databases, logs, or analysis output to Git.
