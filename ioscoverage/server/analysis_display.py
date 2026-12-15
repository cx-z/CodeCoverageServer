"""Read-only analysis labels, separate from durable scheduler attempt status."""

import sqlite3

from ioscoverage.storage.coverage_store import CoverageStoreError


def analysis_display_status(state, coverage_store):
    """Relabels only an engine-certified input wait after all independent work succeeded.

    Both producers emit input_readiness only after their own validation and
    publication pass succeeds. Legacy build_selection failures carry no such
    guarantee and remain Failed until a new attempt establishes its outcome.
    """

    status = state.get("status")
    if (status != "failed" or state.get("error_stage") != "input_readiness" or
            state.get("error_code") not in
            ("current_build_not_found", "current_build_has_no_analyzable_runs")):
        return status
    try:
        return coverage_store.get_current_build_readiness(state["cycle_id"]) or status
    except (CoverageStoreError, sqlite3.Error):
        return status
