"""Cycle-only MR mark projection and row-action validation."""

from ioscoverage.storage.reports import CoverageReportError


def attach_marks(snapshot, marks, version, head_sha):
    """Computes uncovered subsets and row badges from the same fixed presentation."""

    state, records, _, _ = marks
    current = state["version"] == version
    active = {(record["path"], record["line"]): record["id"] for record in records
              if current and record["version"] == version and record["head_sha"] == head_sha}
    details = {}
    files = []
    total = 0
    partial = 0
    for source_file in snapshot["files"]:
        file_id = source_file["file_id"]
        source_detail = snapshot["details"][file_id]
        lines = []
        count = 0
        for line in source_detail["lines"]:
            if line.get("partially_covered") and line["state"] == "uncovered":
                partial += 1
            elif current and line.get("_mark_evidence") and line["state"] == "uncovered":
                annotation = active.get((source_file["repo_relative_path"], line["new_line_number"]))
                if annotation:
                    line = {**line, "marked_unreachable": annotation}
                    count += 1
                else:
                    line = {**line, "can_mark_unreachable": True}
            lines.append(line)
        file = {**source_file, "marked_unreachable": count}
        details[file_id] = {**source_detail, "file": file, "lines": lines}
        files.append(file)
        total += count
    return {**snapshot, "details": details, "files": files,
            "summary": {**snapshot["summary"], "marked_unreachable": total, "partially_covered": partial}}


def apply_mark_action(store, view, snapshot, actor, payload, check_evidence):
    """Validates the submitted coordinate and binds the decision to the SQLite revision."""

    def expired():
        return CoverageReportError("presentation_expired", "The MR view has changed. Refresh and try again")

    if payload["page_version"] != view["page_version"] or not view["presentation_id"]:
        raise expired()
    detail = snapshot["details"].get(payload["file_id"])
    matching = [row for row in detail["lines"] if row["new_line_number"] == payload["line"]] if detail else []
    line = matching[0] if len(matching) == 1 else {}
    path = detail["file"]["repo_relative_path"] if detail else None
    annotation = line.get("marked_unreachable")
    revoke = payload["action"] == "revoke"
    marks = snapshot["mark_identity"]
    if payload["presentation_id"] != view["presentation_id"]:
        # An exact replay can acknowledge its own active mark. It never mutates a stale view.
        if not revoke and annotation:
            current = store.snapshot(view["cycle"]["id"], include_history=False)
            if current and current[0]["revision"] == marks["revision"] and any(
                    record["id"] == annotation and record["created_by"] == actor
                    and record["creation_presentation"] == payload["presentation_id"]
                    and record["creation_evidence"] == marks["evidence"]
                    for record in current[1]):
                check_evidence()
                return {"annotation_id": annotation, "marked": True}
        raise expired()
    if revoke:
        if annotation != payload["annotation_id"]:
            raise expired()
    elif not (line.get("can_mark_unreachable") or annotation):
        raise CoverageReportError("line_not_markable", "This line has no uncovered evidence eligible for annotation")
    return store.write(
        view["cycle"]["id"], marks["version"], marks["revision"],
        (view["report"] or {}).get("generation"), actor, path, payload["line"],
        view["mr"]["diff"]["head_sha"], payload["presentation_id"], marks["evidence"],
        annotation if revoke else None, check_evidence)
