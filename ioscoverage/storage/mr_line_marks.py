"""SQLite ownership for Cycle line marks and fixed-MR observation cursors."""

import uuid
from datetime import datetime, timezone

from ioscoverage.storage.database import DatabaseMixin
from ioscoverage.storage.reports import CoverageReportError


def scoped_round(method):
    """Resolve round ownership per invocation, never retain mutable request context."""
    from functools import wraps
    @wraps(method)
    def call(self, cycle_id, *args, **kwargs):
        with self._database() as connection:
            if self.task_id is None:
                row = connection.execute('SELECT r.task_id FROM cycle_rounds r JOIN coverage_cycles c ON c.id=r.cycle_id WHERE c.id=? AND r.round_number=c.current_round',(cycle_id,)).fetchone()
                task_id = row[0] if row else cycle_id
            else:
                task_id = self.task_id
        return method(self,task_id,*args,**kwargs)
    return call


class MRLineMarkStore(DatabaseMixin):
    """Commits annotation mutations and Git-verified transitions by revision."""

    def __init__(self, database_path, task_id=None):
        self.database_path = database_path
        self.task_id = task_id

    @staticmethod
    def version_key(page_version):
        """Keeps numeric GitLab IDs sortable without narrowing them to SQLite integers."""

        return page_version.zfill(19)

    @scoped_round
    def snapshot(self, cycle_id, *, include_history=True):
        """Reads marks, watermark and unreconciled observations from one SQLite snapshot."""

        with self._database() as connection:
            connection.execute("BEGIN")
            state = self._state(connection, cycle_id)
            if state is None:
                return None
            marks = tuple(dict(row) for row in connection.execute(
                """SELECT * FROM mr_line_marks WHERE cycle_id = ? AND status = 'active'
                   ORDER BY id""", (cycle_id,)))
            observations = tuple(connection.execute(
                """SELECT version, head_sha FROM mr_mark_observations
                   WHERE cycle_id = ? ORDER BY version""", (cycle_id,))) if include_history else ()
            submissions = frozenset(tuple(row) for row in connection.execute(
                """SELECT mark.original_version, mark.original_path, mark.original_line
                   FROM mr_mark_observations AS observed JOIN mr_line_marks AS mark
                   ON mark.cycle_id = observed.cycle_id AND mark.original_version = observed.version
                   WHERE observed.cycle_id = ?""", (cycle_id,))) if observations else frozenset()
            return dict(state), marks, observations, submissions

    @scoped_round
    def tracks_marks(self, cycle_id):
        """Checks whether the Cycle has a durable observation watermark."""

        with self._database() as connection:
            return self._state(connection, cycle_id) is not None and not self._archived(connection,cycle_id)

    @scoped_round
    def pending_heads(self, cycle_id, limit, *, after="", through=None):
        """Pages distinct heads by first observation within one recovery round."""

        with self._database() as connection:
            if through is None:
                state = self._state(connection, cycle_id)
                if state is None:
                    return "", ()
                through = state["version"]
            heads = tuple(connection.execute(
                """SELECT MIN(version) AS first_version, head_sha
                   FROM mr_mark_observations WHERE cycle_id = ?
                   GROUP BY head_sha HAVING MIN(version) > ? AND MIN(version) <= ?
                   ORDER BY first_version LIMIT ?""", (cycle_id, after, through, limit)))
            return through, heads

    @scoped_round
    def observe(self, cycle_id, page_version, head_sha):
        """Persists a newer verified GitLab version before attempting fixed-object reads."""

        version = self.version_key(page_version)
        with self._database() as connection:
            if self._archived(connection,cycle_id):
                return False
            state = self._state(connection, cycle_id)
            if state is not None and state["version"] >= version:
                return False
            connection.execute("BEGIN IMMEDIATE")
            if self._archived(connection,cycle_id):
                return False
            state = self._state(connection, cycle_id)
            if state is not None and state["version"] >= version:
                return False
            connection.execute(
                """INSERT INTO mr_mark_state VALUES (?, ?, 0)
                   ON CONFLICT(cycle_id) DO UPDATE SET
                       version = excluded.version, revision = revision + 1""",
                (cycle_id, version))
            connection.execute(
                """INSERT INTO mr_mark_observations
                   SELECT ?, ?, ? WHERE EXISTS (
                       SELECT 1 FROM mr_line_marks WHERE cycle_id = ? AND status = 'active'
                   )""", (cycle_id, version, head_sha, cycle_id))
            return True

    @scoped_round
    def advance(self, cycle_id, revision, transitions):
        """Applies only transitions computed from the still-current durable snapshot."""

        with self._database() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if self._archived(connection,cycle_id):
                return False
            if self._state(connection, cycle_id)["revision"] != revision:
                return False
            for mark_id, version, head_sha, location, status in transitions:
                if status != "active":
                    connection.execute(
                        """UPDATE mr_line_marks SET version = ?, head_sha = ?,
                           status = ?, ended_at = ? WHERE id = ?""",
                        (version, head_sha, status, self._now(), mark_id))
                else:
                    connection.execute(
                        """UPDATE mr_line_marks SET version = ?, head_sha = ?, path = ?, line = ?
                           WHERE id = ?""", (version, head_sha, *location, mark_id))
            self._changed(connection, cycle_id)
            return True

    @scoped_round
    def write(self, cycle_id, version, revision, generation, actor, path, line,
              head_sha, presentation_id, evidence_id, annotation_id, check_evidence):
        """Commits the validated row action against the current Cycle and evidence generation."""

        with self._database() as connection:
            # Both independent publishers take this writer lock at their visibility boundary.
            connection.execute("BEGIN IMMEDIATE")
            lifecycle = connection.execute('SELECT lifecycle FROM cycle_rounds WHERE task_id=?',(cycle_id,)).fetchone()
            if lifecycle is None or lifecycle[0] != 'active':
                raise CoverageReportError('cycle_round_ended','This testing round is read-only')
            state = self._state(connection, cycle_id)
            success = connection.execute(
                "SELECT latest_success_generation FROM cycle_analysis_states WHERE cycle_id = ?",
                (cycle_id,)).fetchone()
            if (state is None or state["version"] != version
                    or (success[0] if success is not None else None) != generation):
                raise CoverageReportError("presentation_expired", "The MR view has changed. Refresh and try again")

            active = connection.execute(
                """SELECT id, created_by, creation_presentation, creation_evidence, head_sha FROM mr_line_marks WHERE cycle_id = ? AND version = ?
                   AND path = ? AND line = ? AND status = 'active'""",
                (cycle_id, version, path, line)).fetchone()
            if state["revision"] != revision:
                # Concurrent copies of the same request can acknowledge only their own
                # still-active mark. This path never mutates a stale view or revokes a UUID.
                if (annotation_id is None and active is not None and active["created_by"] == actor
                        and active["creation_presentation"] == presentation_id
                        and active["creation_evidence"] == evidence_id and active["head_sha"] == head_sha):
                    check_evidence()
                    return {"annotation_id": active["id"], "marked": True}
                raise CoverageReportError("presentation_expired", "The MR view has changed. Refresh and try again")

            if annotation_id is not None:
                if active is None or active["id"] != annotation_id:
                    raise CoverageReportError("presentation_expired", "The annotation has changed. Refresh and try again")
                connection.execute(
                    """UPDATE mr_line_marks SET status = 'revoked', ended_by = ?, ended_at = ?
                       WHERE id = ?""", (actor, self._now(), annotation_id))
                result = {"annotation_id": annotation_id, "marked": False}
            elif active is not None:
                check_evidence()
                return {"annotation_id": active["id"], "marked": True}
            else:
                annotation_id = str(uuid.uuid4())
                connection.execute(
                    """INSERT INTO mr_line_marks (
                        id, cycle_id, original_version, original_head, original_path, original_line, created_by,
                        created_at, creation_presentation, creation_evidence, version, head_sha,
                        path, line, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')""",
                    (annotation_id, cycle_id, version, head_sha, path, line, actor, self._now(),
                     presentation_id, evidence_id, version, head_sha, path, line))
                result = {"annotation_id": annotation_id, "marked": True}
            self._changed(connection, cycle_id)
            check_evidence()
            return result

    @staticmethod
    def _archived(connection,task_id):
        row=connection.execute('SELECT lifecycle FROM cycle_rounds WHERE task_id=?',(task_id,)).fetchone()
        return row is not None and row[0]=='archived'

    @staticmethod
    def _state(connection, cycle_id):
        return connection.execute(
            "SELECT version, revision FROM mr_mark_state WHERE cycle_id = ?", (cycle_id,)).fetchone()

    @staticmethod
    def _changed(connection, cycle_id):
        """Advances presentation identity and prunes observations every active cursor has passed."""

        connection.execute("UPDATE mr_mark_state SET revision = revision + 1 WHERE cycle_id = ?", (cycle_id,))
        connection.execute(
            """DELETE FROM mr_mark_observations WHERE cycle_id = ? AND NOT EXISTS (
                   SELECT 1 FROM mr_line_marks AS mark WHERE mark.cycle_id = ?
                   AND mark.status = 'active' AND mark.version < mr_mark_observations.version
               )""", (cycle_id, cycle_id))

    @staticmethod
    def _now():
        return datetime.now(timezone.utc).isoformat()
