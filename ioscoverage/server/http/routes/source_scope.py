"""Packaging-only scope import; persistence owns validation and publication."""

from http import HTTPStatus

from ioscoverage.storage.common import CoverageStoreError
from ioscoverage.storage.android_source_scope import MAX_BYTES


class SourceScopeRoutesMixin:
    def _handle_source_scope_post(self, cycle_id):
        """Add fixed-head scope evidence without scheduling analysis or changing inputs."""
        try:
            model = self._read_json_body(maximum_bytes=MAX_BYTES,strict=True)
            reference = self.config.coverage_store.register_source_scope(cycle_id, model)
        except CoverageStoreError as error:
            self._send_domain_error(error)
            return
        self._send_json(HTTPStatus.CREATED, dict(status='registered', **reference))
