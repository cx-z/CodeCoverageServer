"""Packaging-only capability discovery, separate from public liveness."""
from http import HTTPStatus


class CapabilityRoutesMixin:
    def _handle_capabilities(self):
        """Reports receipt support separately from production analysis availability."""
        from ioscoverage.analysis.android.toolchain import load
        try:
            load(self.config.data_dir.parent)
            android_analysis = True
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            android_analysis = False
        self._send_json(HTTPStatus.OK, {
            "schema_version": 1,
            "platforms": {
                "ios": {"coverage_engine": "llvm", "build_schema": 1, "run_schema": 1, "analysis": True},
                "android": {"coverage_engine": "jacoco", "build_schema": 2, "run_schema": 2,
                            "analysis": android_analysis, "registration": True,
                            "source_scope_contract": "android-source-scope/1",
                            "run_aggregation_contract": "android-run-aggregation/1"},
            },
        })
