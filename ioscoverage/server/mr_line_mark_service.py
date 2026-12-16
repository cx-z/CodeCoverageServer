"""Shared Web/MCP permission and payload boundary for current MR row actions."""
import re
from ioscoverage.storage.coverage_store import CoverageStoreError


def validate_mark_payload(payload):
    """Accepts only server-issued coordinates and the current revocation UUID."""
    fields = {"action", "page_version", "presentation_id", "file_id", "line"}
    action = payload.get("action")
    if action == "revoke":
        fields.add("annotation_id")
    if (action not in ("mark", "revoke") or set(payload) != fields
            or type(payload["line"]) is not int or not 0 < payload["line"] < 2**63):
        raise CoverageStoreError("invalid_fields", "MR line action is invalid")
    patterns = {"page_version": r"[1-9][0-9]{0,18}", "presentation_id": r"[0-9a-f]{64}",
                "file_id": r"[0-9a-f]{64}"}
    if action == "revoke":
        patterns["annotation_id"] = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    if any(not isinstance(payload[key], str) or re.fullmatch(pattern, payload[key]) is None
           for key, pattern in patterns.items()):
        raise CoverageStoreError("invalid_fields", "MR line action is invalid")


class MRLineMarkService:
    """Delegates all source/evidence/revision invariants to the existing resolver transaction."""

    def __init__(self, coverage_store, resolver):
        """Captures fixed domain collaborators without HTTP or database connections."""
        self.store=coverage_store
        self.resolver=resolver

    def can_manage(self, cycle_id, principal):
        """Uses the same submitter/admin rule for both user credential types."""
        if principal is None or principal.kind not in ('web_user','mcp_user'):
            return False
        if principal.kind=='mcp_user' and not {'mcp_read','mcp_line_mark'} <= principal.scopes:
            return False
        return principal.role=='admin' or (principal.role=='developer' and
            self.store.user_submitted_cycle(str(principal.user_id),cycle_id))

    def write(self, cycle_id, principal, payload):
        """Checks authorization and opaque payload before any live MR lookup or row write."""
        if principal.kind=='mcp_user' and not {'mcp_read','mcp_line_mark'} <= principal.scopes:
            raise CoverageStoreError('insufficient_scope','mcp_line_mark scope is required')
        if not self.can_manage(cycle_id,principal):
            raise CoverageStoreError('cycle_not_found','Cycle is not visible')
        validate_mark_payload(payload)
        if self.resolver is None:
            raise CoverageStoreError('upstream_unavailable','MR service is unavailable')
        return self.resolver.write_cycle_mark(cycle_id,str(principal.user_id),payload)
