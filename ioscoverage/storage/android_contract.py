"""Strict Android object identities, shared by registration and pending promotion."""

from ioscoverage.storage.common import CoverageStoreError, SHA256_PATTERN

JACOCO_VERSION = "0.8.16"
RUN_AGGREGATION_CONTRACT = "android-run-aggregation/1"


def validate_manifest(store, manifest):
    """Validates the versioned Android envelope without accepting paths or commands."""
    fields = {"schema_version", "platform", "coverage_engine", "build_id", "cycle_id",
              "git_sha", "target_sha_at_build", "merge_base_sha", "application_id", "variant",
              "version_name", "version_code", "jacoco_version", "process_scope", "artifacts",
              "toolchain", "scope_policy"}
    if set(manifest) != fields or type(manifest.get("schema_version")) is not int or manifest["schema_version"] != 2:
        raise CoverageStoreError("invalid_manifest", "Android manifest fields do not match schema 2")
    if (manifest["platform"], manifest["coverage_engine"], manifest["jacoco_version"], manifest["process_scope"], manifest["scope_policy"]) != ("android", "jacoco", JACOCO_VERSION, "main", "all-packaged-v1"):
        raise CoverageStoreError("invalid_manifest", "unsupported Android engine or collection policy")
    result = dict(manifest)
    for field in ("build_id", "cycle_id"):
        result[field] = store._require_uuid_field(manifest, field)
    for field in ("git_sha", "target_sha_at_build", "merge_base_sha"):
        result[field] = store._require_git_sha(manifest, field)
    for field in ("application_id", "variant", "version_name"):
        store._require_text(manifest, field)
    if type(manifest["version_code"]) is not int or manifest["version_code"] <= 0:
        raise CoverageStoreError("invalid_manifest", "version_code must be positive")
    toolchain = manifest["toolchain"]
    if not isinstance(toolchain, dict) or set(toolchain) != {"agp", "gradle", "kotlin", "jdk"}:
        raise CoverageStoreError("invalid_manifest", "toolchain fields are required")
    for field in toolchain:
        store._require_text(toolchain, field)
    artifacts = manifest["artifacts"]
    if not isinstance(artifacts, dict) or set(artifacts) != {"apk", "analysis_bundle"}:
        raise CoverageStoreError("invalid_artifact_set", "Android requires apk and analysis_bundle")
    for role, name in (("apk", "app.apk"), ("analysis_bundle", "analysis_bundle.zip")):
        value = artifacts[role]
        if not isinstance(value, dict) or set(value) != {"filename", "size", "sha256"} or value["filename"] != name:
            raise CoverageStoreError("invalid_manifest", "Android artifact descriptor is invalid")
        if type(value["size"]) is not int or value["size"] <= 0 or not isinstance(value["sha256"], str) or not SHA256_PATTERN.fullmatch(value["sha256"]):
            raise CoverageStoreError("invalid_manifest", "Android artifact size or digest is invalid")
    return result


def validate_run(store, metadata):
    """Checks schema 2 without adding defaults to the canonical metadata hash."""
    required = {"schema_version", "platform", "profile_format", "application_id", "variant", "jacoco_version",
                "run_id", "cycle_id", "build_id", "device_id", "process_id", "launch_id", "captured_at"}
    if not required.issubset(metadata) or set(metadata) - required - {"app_state", "trigger_reason", "aggregation"}:
        raise CoverageStoreError("invalid_metadata", "Android metadata fields do not match schema 2")
    if type(metadata["schema_version"]) is not int or (metadata["schema_version"], metadata["platform"], metadata["profile_format"], metadata["jacoco_version"]) != (2, "android", "jacoco_exec", JACOCO_VERSION):
        raise CoverageStoreError("invalid_metadata", "unsupported Android metadata identity")
    legacy = {k: v for k, v in metadata.items() if k not in {"platform", "profile_format", "application_id", "variant", "jacoco_version", "aggregation"}}
    legacy["schema_version"] = 1
    result = store._validate_run_metadata(legacy)
    for field in ("application_id", "variant"):
        store._require_text(metadata, field)
    validate_run_aggregation(store, metadata)
    result.update(metadata)
    return result


def run_matches_build(metadata, manifest):
    """Uses the immutable package identity again when pending data is promoted."""
    if manifest.get("schema_version") == 2:
        return metadata.get("schema_version") == 2 and all(metadata.get(k) == manifest.get(k) for k in ("platform", "application_id", "variant", "jacoco_version", "build_id", "cycle_id"))
    return metadata.get("schema_version") == 1


def validate_run_aggregation(store, metadata):
    """Android provenance is bounded declaration only; it creates no source Run or deletion authority."""
    if "aggregation" not in metadata:
        return
    from ioscoverage.storage.run_aggregation import validate_aggregation
    aggregation = metadata["aggregation"]
    if not isinstance(aggregation, dict) or not isinstance(aggregation.get("sources"), list):
        raise CoverageStoreError("invalid_metadata", "invalid Android aggregation")
    required = {"run_id", "launch_id", "process_id", "captured_at", "size", "sha256", "metadata_sha256"}
    if any(not isinstance(source, dict) or set(source) != required for source in aggregation["sources"]):
        raise CoverageStoreError("invalid_metadata", "invalid Android source fields")
    if metadata.get("app_state") != "unknown":
        raise CoverageStoreError("invalid_metadata", "invalid Android aggregation state")
    # Reuse the established exact-source validator without changing the submitted canonical bytes.
    validate_aggregation(store, {**metadata, "profile_format": "indexed"})
