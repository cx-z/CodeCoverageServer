"""Source-owned pointer to the external mutable runtime root."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from ioscoverage.memory.config import MemoryMonitoringConfiguration
from ioscoverage.runtime import RuntimeConfigurationError, RuntimePaths
from ioscoverage.source_paths import REPOSITORY_ROOT, repository_path
from ioscoverage.platforms import IMPLEMENTED_PLATFORMS, validated_platforms, validate_registry_platforms


DEFAULT_SERVER_CONFIG_PATH = REPOSITORY_ROOT / "config" / "server.json"


class ServerDeploymentConfigurationError(ValueError):
    """Reports a safe startup configuration error before runtime files are opened."""


@dataclass(frozen=True)
class ServerDeploymentConfiguration:
    """Contains the single external runtime root selected by the developer."""

    runtime_paths: RuntimePaths
    anonymous_read: bool = False
    ios_macho_compression: bool = False
    schema_version: int = 1
    enabled_platforms: frozenset = IMPLEMENTED_PLATFORMS

    memory_monitoring: MemoryMonitoringConfiguration = MemoryMonitoringConfiguration()

    @classmethod
    def load(cls, path: Path = DEFAULT_SERVER_CONFIG_PATH) -> "ServerDeploymentConfiguration":
        """Loads strict deployment JSON without opening mutable runtime files."""

        config_path = Path(path).expanduser().resolve()
        try:
            payload = json.loads(config_path.read_text(encoding="utf-8"))
        except FileNotFoundError as error:
            raise ServerDeploymentConfigurationError(
                "server runtime configuration is missing; copy config/server.example.json "
                "to config/server.json and set runtime_root"
            ) from error
        except (OSError, UnicodeError, ValueError) as error:
            raise ServerDeploymentConfigurationError(
                "config/server.json must be valid UTF-8 JSON"
            ) from error
        paths = cls._parse_runtime_paths(payload)
        version = payload["schema_version"]
        try:
            enabled = validated_platforms(payload["enabled_platforms"] if version == 2 else IMPLEMENTED_PLATFORMS)
        except ValueError as error:
            raise ServerDeploymentConfigurationError(str(error)) from error
        compression = cls._parse_ios_macho_compression(payload)
        if compression and "ios" not in enabled:
            raise ServerDeploymentConfigurationError("ios_macho_compression requires enabled iOS")
        try:
            memory = (MemoryMonitoringConfiguration.parse(payload['memory_monitoring'])
                      if 'memory_monitoring' in payload else MemoryMonitoringConfiguration().validate())
        except ValueError as error:
            raise ServerDeploymentConfigurationError(str(error)) from error
        return cls(
            runtime_paths=paths,
            anonymous_read=cls._parse_anonymous_read(payload),
            ios_macho_compression=compression,
            schema_version=version,
            enabled_platforms=enabled,
            memory_monitoring=memory,
        )

    def validate_registry(self, registry) -> None:
        """Validate the fixed selection before credentials or database initialization."""
        try:
            self.memory_monitoring.validate()
            enabled = validated_platforms(self.enabled_platforms)
            validate_registry_platforms(registry, enabled)
        except ValueError as error:
            raise ServerDeploymentConfigurationError(str(error)) from error

    @staticmethod
    def _parse_runtime_paths(payload: object) -> RuntimePaths:
        """Accepts one repository-relative or external absolute runtime root."""

        if not isinstance(payload, Mapping) or not set(payload).issubset(
            {"schema_version", "runtime_root", "anonymous_read", "ios_macho_compression", "enabled_platforms", "memory_monitoring"}
        ):
            raise ServerDeploymentConfigurationError(
                "config/server.json has unknown or missing fields"
            )
        if "schema_version" not in payload or "runtime_root" not in payload:
            raise ServerDeploymentConfigurationError(
                "config/server.json has unknown or missing fields"
            )
        version = payload["schema_version"]
        if type(version) is not int or version not in (1, 2):
            raise ServerDeploymentConfigurationError(
                "config/server.json schema_version must be 1 or 2"
            )
        if (version == 2) != ("enabled_platforms" in payload):
            raise ServerDeploymentConfigurationError("enabled_platforms is required only in schema 2")
        if version == 2 and not isinstance(payload["enabled_platforms"], list):
            raise ServerDeploymentConfigurationError("enabled_platforms must be a nonempty list")
        runtime_root = payload["runtime_root"]
        if not isinstance(runtime_root, str) or not runtime_root.strip():
            raise ServerDeploymentConfigurationError(
                "runtime_root is empty in config/server.json; set a data directory"
            )
        try:
            return RuntimePaths.from_root(repository_path(runtime_root))
        except (RuntimeConfigurationError, ValueError) as error:
            raise ServerDeploymentConfigurationError(str(error)) from error

    @staticmethod
    def _parse_anonymous_read(payload: Mapping[str, object]) -> bool:
        """Reads the optional read-only access flag; defaults to token-protected."""

        value = payload.get("anonymous_read", False)
        if not isinstance(value, bool):
            raise ServerDeploymentConfigurationError(
                "anonymous_read in config/server.json must be a boolean"
            )
        return value

    @staticmethod
    def _parse_ios_macho_compression(payload: Mapping[str, object]) -> bool:
        """Opt in only new iOS coverage-binary publication, without changing Build identity."""

        value = payload.get("ios_macho_compression", False)
        if not isinstance(value, bool):
            raise ServerDeploymentConfigurationError("ios_macho_compression must be a boolean")
        return value
