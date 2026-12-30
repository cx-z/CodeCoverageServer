#!/usr/bin/env python3
"""Service dependency assembly for the multi-project coverage platform."""

import argparse
import logging
import os
from contextlib import ExitStack
import secrets
import uuid
from pathlib import Path
from typing import Callable, Optional

from ioscoverage.memory.config import MemoryMonitoringConfiguration
from ioscoverage.memory.controller import MemoryMonitor
from ioscoverage.analysis.process_orchestrator import ProcessCycleAnalysisOrchestrator
from ioscoverage.analysis.scheduler import AnalysisScheduler
from ioscoverage.integrations.gitlab_mr import GitLabMRClient
from ioscoverage.integrations.xcode_artifacts import DEFAULT_DEVELOPER_DIR, ArtifactValidationError
from ioscoverage.projects import ProjectRegistry, ProjectRegistryError
from ioscoverage.runtime import RuntimePaths, RuntimeConfigurationError
from ioscoverage.server.config import *
from ioscoverage.server.deployment import (
    ServerDeploymentConfiguration,
    ServerDeploymentConfigurationError,
)
from ioscoverage.platforms import IMPLEMENTED_PLATFORMS, validated_platforms, validate_registry_platforms
from ioscoverage.server.platform_dependencies import prepare_platform_dependencies
from ioscoverage.server.http.server import ProbeHTTPServer
from ioscoverage.server.mr_mark_observer import MRMarkObserver
from ioscoverage.storage.mr_line_marks import MRLineMarkStore
from ioscoverage.server.mr_coverage_resolver import MergeRequestCoverageResolver
from ioscoverage.server.repository_sync import (
    DEFAULT_REPOSITORY_SYNC_INTERVAL_SECONDS,
    RepositorySyncService,
)
from ioscoverage.server.logging import configure_logging, write_log
from ioscoverage.server.log_retention import CONSOLE_CAPTURE_ENV, LogRetention
from ioscoverage.lifecycle.analysis_diagnostics import AnalysisDiagnosticRetention, finish_attempt, recover_stopped_attempts
from ioscoverage.server.termination import TerminationSignals
from ioscoverage.storage.analysis_state import AnalysisStateStoreError
from ioscoverage.storage.accounts import AccountStore, AccountStoreError
from ioscoverage.storage.coverage_store import CoverageStore
from ioscoverage.storage.reports import CoverageReportStore
from ioscoverage.storage.tokens import TokenStore
from ioscoverage.storage.retained_evidence import RetainedBuildEvidenceStore
from ioscoverage.lifecycle.runtime_lock import RuntimeLockError, RuntimeProcessLock
from ioscoverage.lifecycle.cleanup import RuntimeDataCleaner
from ioscoverage.lifecycle.manager import (
    DEFAULT_CLEANUP_INTERVAL_SECONDS,
    RuntimeCleanupManager,
)


def create_server(
    host: str,
    port: int,
    token: str,
    runtime_paths: RuntimePaths,
    project_registry: ProjectRegistry,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    logger: Optional[logging.Logger] = None,
    max_run_bytes: int = DEFAULT_MAX_RUN_BYTES,
    max_build_artifact_bytes: int = DEFAULT_MAX_BUILD_ARTIFACT_BYTES,
    developer_dir: Optional[Path] = None,
    analysis_orchestrator_factory: Optional[Callable[[], object]] = None,
    start_analysis_scheduler: bool = True,
    run_upload_token: Optional[str] = None,
    anonymous_read: bool = False,
    gitlab_mr_client: Optional[GitLabMRClient] = None,
    runtime_process_lock: Optional[RuntimeProcessLock] = None,
    enable_runtime_cleanup: bool = False,
    cleanup_interval_seconds: float = DEFAULT_CLEANUP_INTERVAL_SECONDS,
    packaging_token: Optional[str] = None,
    enable_repository_sync: bool = True,
    enable_mr_finalization: bool = True,
    repository_sync_interval_seconds: float = DEFAULT_REPOSITORY_SYNC_INTERVAL_SECONDS,
    termination_requested: Optional[Callable[[], bool]] = None,
    ios_macho_compression: bool = False,
    enabled_platforms=IMPLEMENTED_PLATFORMS,
    strict_platform_dependencies: bool = False,
    memory_monitoring: MemoryMonitoringConfiguration = MemoryMonitoringConfiguration(),
) -> ProbeHTTPServer:
    """Creates a server whose mutable paths and projects are startup-fixed."""

    memory_monitoring.validate()
    enabled_platforms = validated_platforms(enabled_platforms)
    validate_registry_platforms(project_registry, enabled_platforms)
    if ios_macho_compression and "ios" not in enabled_platforms:
        raise ValueError("ios_macho_compression requires enabled iOS")
    artifact_validator = prepare_platform_dependencies(
        runtime_paths, enabled_platforms, developer_dir, strict_platform_dependencies)
    from ioscoverage.storage.android_measurability import validate_active_contexts
    validate_active_contexts(runtime_paths, project_registry)
    runtime_paths.prepare_directories()
    retained_evidence_store = RetainedBuildEvidenceStore(runtime_paths.analysis_dir)
    from ioscoverage.integrations.macho_compression import MachOCompression
    compression = MachOCompression(
        (runtime_process_lock.lease_descriptor,) if runtime_process_lock is not None else ()
    ) if ios_macho_compression else None
    coverage_store = CoverageStore(
        runtime_paths.database, runtime_paths.data_dir, project_registry, artifact_validator,
        retained_evidence_store=retained_evidence_store,
        macho_compression=compression,
        macho_compression_observer=(lambda event: write_log(
            logger or logging.getLogger("ios_coverage_server"), "ios_macho_compression", **event
        )) if ios_macho_compression else None,
        enabled_platforms=enabled_platforms,
    )
    analysis_state_store = coverage_store.analysis_state_store
    account_store = AccountStore(runtime_paths.database)
    report_store = CoverageReportStore(runtime_paths.analysis_dir, analysis_state_store)
    diagnostics = None
    if runtime_process_lock is not None and runtime_process_lock.is_acquired:
        recover_stopped_attempts(runtime_paths.analysis_dir)
        diagnostics = AnalysisDiagnosticRetention(runtime_paths.analysis_dir,mutation_guard=coverage_store.maintenance_guard)
    instance_id = str(uuid.uuid4())
    memory_monitor = MemoryMonitor(runtime_paths, instance_id, memory_monitoring)
    def memory_metadata(cycle_id):
        cycle = coverage_store.get_cycle(cycle_id)
        definition = project_registry.require(cycle['project'])
        return dict(project=definition.project, platform=definition.platform, engine=definition.coverage_engine)
    cancel_active_analysis = None
    active_analysis_check = None
    if start_analysis_scheduler and analysis_orchestrator_factory is None:
        process_orchestrator = ProcessCycleAnalysisOrchestrator(
            runtime_paths.root,
            project_registry.to_document(),
            (developer_dir or DEFAULT_DEVELOPER_DIR) if "ios" in enabled_platforms else None,
            enabled_platforms=enabled_platforms,
            memory_monitor=memory_monitor if memory_monitoring.enabled else None,
            memory_metadata=memory_metadata,
            diagnostic_finisher=diagnostics.finish_attempt if diagnostics is not None else finish_attempt,
            runtime_lock_descriptor=(
                runtime_process_lock.lease_descriptor
                if runtime_process_lock is not None
                else None
            ),
        )
        analysis_orchestrator_factory = lambda: process_orchestrator
        cancel_active_analysis = process_orchestrator.cancel_active
        active_analysis_check = process_orchestrator.has_active_process_group
    scheduler = (
        AnalysisScheduler(
            analysis_state_store,
            analysis_orchestrator_factory,
            cancel_active_analysis=cancel_active_analysis,
            active_analysis_check=active_analysis_check,
        )
        if start_analysis_scheduler
        else None
    )
    cleanup_manager = None
    if enable_runtime_cleanup:
        if scheduler is None or runtime_process_lock is None:
            raise ValueError("automatic cleanup requires the analysis scheduler and runtime lock")
        cleanup_manager = RuntimeCleanupManager(
            RuntimeDataCleaner(runtime_paths),
            runtime_process_lock,
            scheduler,
            coverage_store,
            logger or logging.getLogger("ios_coverage_server.null"),
            interval_seconds=cleanup_interval_seconds,
        )
    mark_observer = MRMarkObserver(MRLineMarkStore(runtime_paths.database), project_registry)
    merge_request_coverage_resolver = (
        MergeRequestCoverageResolver(
            gitlab_mr_client, coverage_store, analysis_state_store, report_store, mark_observer
        )
        if gitlab_mr_client is not None
        else None
    )
    repository_sync_service = (
        RepositorySyncService(
            coverage_store, gitlab_mr_client,
            logger or logging.getLogger("ios_coverage_server.null"),
            interval_seconds=repository_sync_interval_seconds,
            mark_observer=mark_observer,
            runtime_lock_descriptor=(runtime_process_lock.lease_descriptor
                                     if runtime_process_lock is not None else None),
        )
        if enable_repository_sync and gitlab_mr_client is not None
        else None
    )
    if enable_mr_finalization and repository_sync_service is not None and runtime_process_lock is not None and scheduler is not None:
        from ioscoverage.server.mr_finalization import MRFinalizer
        repository_sync_service.finalizer = MRFinalizer(coverage_store,gitlab_mr_client,scheduler,
            runtime_process_lock,repository_sync_service._synchronizer,
            projection_slots=merge_request_coverage_resolver._projection_slots)
    for owner in (cleanup_manager, merge_request_coverage_resolver,
                  getattr(repository_sync_service, 'finalizer', None), compression):
        if owner is not None:
            owner.memory_monitor = memory_monitor if memory_monitoring.enabled else None
    config = ProbeConfig(
        token=token,
        data_dir=runtime_paths.data_dir,
        max_file_bytes=max_file_bytes,
        max_run_bytes=max_run_bytes,
        max_build_artifact_bytes=max_build_artifact_bytes,
        instance_id=instance_id,
        memory_monitor=memory_monitor,
        logger=logger or logging.getLogger("ios_coverage_server.null"),
        coverage_store=coverage_store,
        analysis_state_store=analysis_state_store,
        analysis_scheduler=scheduler,
        runtime_cleanup_manager=cleanup_manager,
        run_upload_token=run_upload_token,
        packaging_token=packaging_token,
        account_store=account_store,
        mcp_token_store=MCPTokenStore(runtime_paths.database),
        anonymous_read=anonymous_read,
        gitlab_mr_client=gitlab_mr_client,
        report_store=report_store,
        merge_request_coverage_resolver=merge_request_coverage_resolver,
        repository_sync_service=repository_sync_service,
    )
    return ProbeHTTPServer((host, port), config, termination_requested=termination_requested,
                           diagnostic_retention=diagnostics)


def parse_arguments(arguments=None) -> argparse.Namespace:
    """Parses bounded operational limits; runtime root comes from server config."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=None, help="deployment JSON (default: config/server.json)")
    parser.add_argument("--check-config", action="store_true", help="read-only platform, registry and dependency preflight")
    parser.add_argument("--host", default="0.0.0.0", help="listen address")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="listen port")
    parser.add_argument("--disable-mr-finalization",action="store_true",help="pause MR lifecycle writers while retaining archive readers and receipt gates")
    parser.add_argument("--rotate-operator-token", action="store_true", help="rotate operator credential")
    parser.add_argument("--max-file-mib", type=int, default=5)
    parser.add_argument("--max-run-mib", type=int, default=100)
    parser.add_argument("--max-build-artifact-mib", type=int, default=512)
    return parser.parse_args(arguments)


def main() -> None:
    """Defers termination during startup/teardown and closes owners before releasing the lease."""

    arguments = parse_arguments()
    if not 1 <= arguments.port <= 65535:
        raise SystemExit("--port must be between 1 and 65535")
    if not 1 <= arguments.max_file_mib <= 100 or not 1 <= arguments.max_run_mib <= 4096 or not 1 <= arguments.max_build_artifact_mib <= 4096:
        raise SystemExit("upload size limits are invalid")
    try:
        deployment = (ServerDeploymentConfiguration.load(arguments.config)
                      if arguments.config is not None else ServerDeploymentConfiguration.load())
        paths = deployment.runtime_paths
        registry = ProjectRegistry.load(paths.projects_file)
        deployment.validate_registry(registry)
        prepare_platform_dependencies(paths, deployment.enabled_platforms, strict=deployment.schema_version == 2)
        from ioscoverage.storage.android_measurability import validate_active_contexts
        validate_active_contexts(paths,registry)
    except (ServerDeploymentConfigurationError, RuntimeConfigurationError, ProjectRegistryError,
            ArtifactValidationError, ValueError) as error:
        raise SystemExit(getattr(error, "message", str(error)))
    if arguments.check_config:
        print("Configuration valid: schema {}; platforms {}".format(
            deployment.schema_version, ", ".join(sorted(deployment.enabled_platforms))))
        return
    paths.prepare_directories()
    operator_store = TokenStore(paths.operator_token)
    packaging_store = TokenStore(paths.packaging_token)
    run_store = TokenStore(paths.run_upload_token)
    try:
        operator_token = operator_store.rotate() if arguments.rotate_operator_token else operator_store.load_or_create()
        packaging_token = packaging_store.load_or_create()
        run_token = run_store.load_or_create()
    except ValueError as error:
        raise SystemExit(str(error))
    tokens = (operator_token, packaging_token, run_token)
    if any(
        secrets.compare_digest(tokens[left], tokens[right])
        for left, right in ((0, 1), (0, 2), (1, 2))
    ):
        raise SystemExit("operator, packaging, and Run upload tokens must be different")
    gitlab_client = GitLabMRClient(paths.gitlab_token, registry)
    runtime_lock = RuntimeProcessLock(paths.server_lock)
    with TerminationSignals() as termination, ExitStack() as log_lifecycle:
        try:
            runtime_lock.acquire()
            logs = log_lifecycle.enter_context(LogRetention(
                paths.logs_dir, capture_console=os.environ.get(CONSOLE_CAPTURE_ENV) == "1"))
            logger = configure_logging(logs.directory / "server.log")
            logs.start(logger)
            server = create_server(
                arguments.host, arguments.port, operator_token, paths, registry,
                arguments.max_file_mib * 1024 * 1024, logger,
                arguments.max_run_mib * 1024 * 1024,
                arguments.max_build_artifact_mib * 1024 * 1024,
                run_upload_token=run_token, gitlab_mr_client=gitlab_client,
                packaging_token=packaging_token,
                runtime_process_lock=runtime_lock, enable_runtime_cleanup=True,
                anonymous_read=deployment.anonymous_read,
                ios_macho_compression=deployment.ios_macho_compression,
                enabled_platforms=deployment.enabled_platforms,
                strict_platform_dependencies=deployment.schema_version == 2,
                memory_monitoring=deployment.memory_monitoring,
                enable_mr_finalization=not arguments.disable_mr_finalization,
                termination_requested=lambda: termination.requested,
            )
        except (ArtifactValidationError, AnalysisStateStoreError, AccountStoreError, ProjectRegistryError,
                RuntimeLockError, OSError, ValueError) as error:
            log_lifecycle.close()
            runtime_lock.release()
            raise SystemExit(getattr(error, "message", str(error)))
        try:
            if not termination.requested:
                write_log(logger, "server_started", host=arguments.host, port=server.server_port,
                          runtime_root=str(paths.root), project_count=len(registry.projects),
                          max_probe_bytes=server.config.max_file_bytes,
                          max_run_bytes=server.config.max_run_bytes,
                          max_build_artifact_bytes=server.config.max_build_artifact_bytes,
                          anonymous_read=server.config.anonymous_read,
                          instance_id=server.config.instance_id)
                print("iOS coverage platform server started", flush=True)
                print("Listen: http://{}:{}".format(arguments.host, server.server_port), flush=True)
                print("Anonymous read access (MR coverage): {}".format(
                    "enabled" if server.config.anonymous_read else "disabled (operator Token required)"),
                    flush=True)
                print("Runtime root: {}".format(paths.root), flush=True)
                print("Operator token file: {}".format(paths.operator_token), flush=True)
                print("Packaging token file: {}".format(paths.packaging_token), flush=True)
                print("Run upload token file: {}".format(paths.run_upload_token), flush=True)
                print("Projects: {}".format(", ".join(item.project for item in registry.projects)), flush=True)
                print("Stop: press Control-C", flush=True)
                server.serve_forever(poll_interval=0.2)
        except KeyboardInterrupt:
            termination.requested = True
            print("\nStopping...", flush=True)
        finally:
            # Keep TERM/INT deferred while cleanup deletion and worker groups are joined.
            server.server_close()
            write_log(logger, "server_stopped", instance_id=server.config.instance_id)
            log_lifecycle.close()
            runtime_lock.release()


if __name__ == "__main__":
    main()
