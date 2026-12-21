"""Read-only startup checks for selected analysis engines, never package builders."""

import os
import subprocess

from ioscoverage.integrations.xcode_artifacts import DEFAULT_DEVELOPER_DIR, XcodeArtifactValidator
from ioscoverage.lifecycle.runtime_lock import inherited_runtime_lock_descriptors


def prepare_platform_dependencies(paths, enabled, developer_dir=None, strict=False):
    """Return the iOS validator and fail closed for missing schema-2 analysis tools."""
    validator = None
    if "ios" in enabled:
        validator = XcodeArtifactValidator(developer_dir or DEFAULT_DEVELOPER_DIR)
        if strict:
            validator.validate_analysis_tools()
    if strict and "android" in enabled:
        from ioscoverage.analysis.android.toolchain import load
        try:
            java, _home, _identity = load(paths.root)
            environment = dict(os.environ)
            environment.pop("DEVELOPER_DIR", None)
            result = subprocess.run([str(java), "-version"], capture_output=True, text=True,
                                    timeout=30, env=environment,
                                    pass_fds=inherited_runtime_lock_descriptors())
            if result.returncode or 'version "21' not in result.stdout + result.stderr:
                raise ValueError("Java 21 could not execute")
        except Exception as error:
            # Existing helper validators expose safe fixed messages rather than typed
            # dependency errors. Keep missing installation distinct from damaged proof.
            missing = isinstance(error, FileNotFoundError) or str(error) in {
                "Android analyzer is not configured", "Java installation is unavailable",
                "toolchain file is unavailable", "helper implementation missing",
            }
            reason = "is missing" if missing else "integrity or execution validation failed"
            raise ValueError("Android analysis dependency {}; verify Java 21 and helper installation".format(reason)) from error
    return validator
