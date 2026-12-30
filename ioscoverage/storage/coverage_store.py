#!/usr/bin/env python3
"""Unified facade over responsibility-focused coverage persistence mixins."""

import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional

from ioscoverage.projects import ProjectRegistry, ProjectRegistryError
from ioscoverage.platforms import IMPLEMENTED_PLATFORMS, validated_platforms, validate_registry_platforms
from ioscoverage.integrations.xcode_artifacts import XcodeArtifactValidator
from ioscoverage.storage.analysis_state import AnalysisStateStore
from ioscoverage.storage.artifact_files import ArtifactFileMixin
from ioscoverage.storage.builds import BuildStoreMixin
from ioscoverage.storage.common import *
from ioscoverage.storage.cycles import CycleStoreMixin
from ioscoverage.storage.mcp_catalog import MCPCatalogMixin
from ioscoverage.storage.database import DatabaseMixin
from ioscoverage.storage.runs import RunStoreMixin
from ioscoverage.storage.schema import SchemaMixin
from ioscoverage.storage.validation import ValidationMixin
from ioscoverage.storage.retained_evidence import RetainedBuildEvidenceStore


from ioscoverage.storage.cycle_rounds import CycleRoundMixin
from ioscoverage.storage.source_scopes import SourceScopeStoreMixin


class CoverageStore(
    SourceScopeStoreMixin,
    CycleRoundMixin,
    CycleStoreMixin,
    MCPCatalogMixin,
    BuildStoreMixin,
    RunStoreMixin,
    SchemaMixin,
    ArtifactFileMixin,
    DatabaseMixin,
    ValidationMixin,
):
    """Owns SQLite state and corresponding immutable payloads through one API."""
    def __init__(
        self,
        database_path: Path,
        data_dir: Path,
        project_registry: ProjectRegistry,
        artifact_validator: Optional[XcodeArtifactValidator] = None,
        retained_evidence_store: RetainedBuildEvidenceStore = None,
        macho_compression=None,
        macho_compression_observer=None,
        enabled_platforms=IMPLEMENTED_PLATFORMS,
    ):
        """Initializes schema and the process-local mutation lock for one store."""

        self.enabled_platforms = validated_platforms(enabled_platforms)
        validate_registry_platforms(project_registry, self.enabled_platforms)
        if macho_compression is not None and "ios" not in self.enabled_platforms:
            raise ValueError("iOS compression requires enabled iOS")
        self.database_path = database_path.resolve()
        self.data_dir = data_dir.resolve()
        self.project_registry = project_registry
        self.artifact_validator = artifact_validator
        self.retained_evidence_store = retained_evidence_store
        self.macho_compression = macho_compression
        self.macho_compression_observer = macho_compression_observer
        self._mutation_lock = threading.RLock()
        self._android_receipt_lock = threading.RLock()
        from ioscoverage.lifecycle.reader_gate import RuntimeReaderGate
        self.reader_gate = RuntimeReaderGate()
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize_schema()
        self._bind_project_platforms()
        self.analysis_state_store = AnalysisStateStore(self.database_path)

    def _bind_project_platforms(self) -> None:
        """Pins startup registry identities; historical projects cannot change platform."""

        with self._database() as connection:
            connection.execute("BEGIN IMMEDIATE")
            historical = {row[0] for row in connection.execute("SELECT DISTINCT project FROM coverage_cycles")}
            for definition in self.project_registry.projects:
                row = connection.execute("SELECT platform, coverage_engine FROM project_platforms WHERE project=?", (definition.project,)).fetchone()
                expected = (definition.platform, definition.coverage_engine)
                if row is None and definition.project in historical:
                    row = ("ios", "llvm")
                if row is not None and tuple(row) != expected:
                    raise CoverageStoreError("project_platform_conflict", "historical project platform cannot change")
                connection.execute("INSERT OR IGNORE INTO project_platforms VALUES (?, ?, ?)", (definition.project,) + expected)

    @contextmanager
    def maintenance_guard(
        self, cancellation_event: Optional[threading.Event] = None
    ) -> Iterator[None]:
        """Serializes maintenance, cancelling only before the guard is acquired."""

        acquired = []
        try:
            for lock in (self._android_receipt_lock, self._mutation_lock):
                if cancellation_event is None:
                    lock.acquire()
                else:
                    while not lock.acquire(timeout=0.1):
                        if cancellation_event.is_set():
                            raise CoverageStoreMaintenanceCancelled()
                acquired.append(lock)
                if cancellation_event is not None and cancellation_event.is_set():
                    raise CoverageStoreMaintenanceCancelled()
            yield
        finally:
            for lock in reversed(acquired):
                lock.release()

    def project_definition(self, project: object):
        """Returns one trusted registered project as a stable storage error."""

        try:
            definition = self.project_registry.require(project)
            if definition.platform not in self.enabled_platforms:
                raise CoverageStoreError("platform_not_enabled", "project platform is not enabled")
            return definition
        except ProjectRegistryError as error:
            raise CoverageStoreError(error.code, error.message) from error


class CoverageStoreMaintenanceCancelled(RuntimeError):
    """Signals cancellation before online cleanup enters its destructive guard."""

    def __init__(self):
        super().__init__("maintenance wait was cancelled during shutdown")
