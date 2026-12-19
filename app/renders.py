"""Render requests stored beside jobs.

This module only stores rows. It does not check that the job is a map or a
shift, and it does not delete files. A missing job is reported before insert.
The foreign key remains the backstop.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from . import db as db_module

STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_FINISHED = "finished"
STATUS_FAILED = "failed"
STATUS_SUPERSEDED = "superseded"

INTERRUPTED_MESSAGE = (
    "The server restarted while this render was running. Please run it again."
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_params(raw) -> dict:
    if not raw:
        return {}
    parsed = json.loads(raw)
    return parsed if isinstance(parsed, dict) else {}


def _row_to_dict(row) -> dict:
    result = dict(row)
    result["params"] = _parse_params(result.pop("params_json", None))
    return result


def _require_job_id(job_id) -> str:
    if not isinstance(job_id, str) or job_id == "":
        raise ValueError("Job was not found.")
    return job_id


def request_render(job_id, params: dict) -> int:
    """Store a queued render and return its revision. The first revision is 1.

    Older queued renders of this job become superseded. A running render is
    left as it is. None, a non-string, a blank id, and a missing job are
    ValueError and do not insert a row.
    """
    job_id = _require_job_id(job_id)
    payload = json.dumps(params)
    conn = db_module.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            found = conn.execute("SELECT 1 FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if found is None:
                raise ValueError("Job was not found.")
            revision = conn.execute(
                "SELECT COALESCE(MAX(revision), 0) + 1 FROM renders WHERE job_id = ?",
                (job_id,),
            ).fetchone()[0]
            conn.execute(
                "UPDATE renders SET status = ?, finished_at = ? "
                "WHERE job_id = ? AND status = ?",
                (STATUS_SUPERSEDED, _now(), job_id, STATUS_QUEUED),
            )
            conn.execute(
                "INSERT INTO renders "
                "(job_id, revision, params_json, status, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (job_id, int(revision), payload, STATUS_QUEUED, _now()),
            )
            conn.commit()
            return int(revision)
        except Exception:
            conn.rollback()
            raise
    finally:
        conn.close()


def count_queued(now=None) -> int:
    """Queued renders that claim_next_render would still start.

    A row with no job id is not counted. A queued render whose job has
    expired is not counted. This read and the later insert are not one
    transaction, so concurrent requests can go a few past the cap.
    """
    from . import jobs

    conn = db_module.get_connection()
    try:
        rows = conn.execute(
            "SELECT job_id FROM renders WHERE status = ? AND job_id IS NOT NULL",
            (STATUS_QUEUED,),
        ).fetchall()
        count = 0
        for row in rows:
            job_row = conn.execute(
                "SELECT * FROM jobs WHERE id = ?", (row["job_id"],)
            ).fetchone()
            if job_row is None:
                continue
            job = jobs._row_to_dict(job_row)
            if jobs.effective_status(job, now=now) == jobs.STATUS_EXPIRED:
                continue
            count += 1
        return count
    finally:
        conn.close()


def latest_render(job_id: str) -> dict | None:
    """The highest revision for this job, any status, or None."""
    if not isinstance(job_id, str) or job_id == "":
        return None
    conn = db_module.get_connection()
    try:
        row = conn.execute(
            "SELECT * FROM renders WHERE job_id = ? ORDER BY revision DESC LIMIT 1",
            (job_id,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return _row_to_dict(row)


def claim_next_render(now=None) -> dict | None:
    """Take the oldest queued render whose job has not expired.

    Rows with no job id are not part of this queue. An expired job leaves
    its render queued. The returned row is running and includes started_at.
    """
    from . import jobs

    conn = db_module.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            rows = conn.execute(
                "SELECT * FROM renders WHERE status = ? AND job_id IS NOT NULL "
                "ORDER BY created_at, id",
                (STATUS_QUEUED,),
            ).fetchall()
            chosen = None
            for row in rows:
                job_row = conn.execute(
                    "SELECT * FROM jobs WHERE id = ?", (row["job_id"],)
                ).fetchone()
                if job_row is None:
                    continue
                job = jobs._row_to_dict(job_row)
                if jobs.effective_status(job, now=now) == jobs.STATUS_EXPIRED:
                    continue
                chosen = row
                break
            if chosen is None:
                conn.commit()
                return None
            updated = conn.execute(
                "UPDATE renders SET status = ?, started_at = ? "
                "WHERE id = ? AND status = ?",
                (STATUS_RUNNING, _now(), chosen["id"], STATUS_QUEUED),
            )
            if updated.rowcount != 1:
                conn.commit()
                return None
            fresh = conn.execute(
                "SELECT * FROM renders WHERE id = ?", (chosen["id"],)
            ).fetchone()
            conn.commit()
            return _row_to_dict(fresh)
        except Exception:
            conn.rollback()
            raise
    finally:
        conn.close()


def _unchanged_finish() -> dict:
    return {
        "applied": False,
        "status": "unchanged",
        "revision": None,
        "delete_own_folder": False,
        "previous_revision": None,
    }


def mark_render_finished(render_id: int, outputs: list) -> dict:
    """Finish a running render, or supersede it when a newer revision exists.

    outputs is a list of file names and is stored as given. A missing row
    or a row that is not running is left unchanged. No files are deleted.
    """
    conn = db_module.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT * FROM renders WHERE id = ?", (render_id,)
            ).fetchone()
            if row is None or row["status"] != STATUS_RUNNING:
                conn.commit()
                return _unchanged_finish()
            job_id = row["job_id"]
            revision = int(row["revision"])
            newer = conn.execute(
                "SELECT 1 FROM renders WHERE job_id = ? AND revision > ?",
                (job_id, revision),
            ).fetchone()
            if newer is not None:
                conn.execute(
                    "UPDATE renders SET status = ?, finished_at = ? WHERE id = ?",
                    (STATUS_SUPERSEDED, _now(), render_id),
                )
                conn.commit()
                return {
                    "applied": True,
                    "status": STATUS_SUPERSEDED,
                    "revision": revision,
                    "delete_own_folder": True,
                    "previous_revision": None,
                }
            previous = conn.execute(
                "SELECT MAX(revision) FROM renders "
                "WHERE job_id = ? AND status = ? AND id != ?",
                (job_id, STATUS_FINISHED, render_id),
            ).fetchone()[0]
            conn.execute(
                "UPDATE renders SET status = ?, finished_at = ? WHERE id = ?",
                (STATUS_FINISHED, _now(), render_id),
            )
            stored = {
                "revision": revision,
                "params": _parse_params(row["params_json"]),
                "outputs": outputs,
            }
            conn.execute(
                "UPDATE jobs SET render_json = ? WHERE id = ?",
                (json.dumps(stored), job_id),
            )
            conn.commit()
            return {
                "applied": True,
                "status": STATUS_FINISHED,
                "revision": revision,
                "delete_own_folder": False,
                "previous_revision": None if previous is None else int(previous),
            }
        except Exception:
            conn.rollback()
            raise
    finally:
        conn.close()


def mark_render_failed(render_id: int, message: str) -> bool:
    """Mark a running render failed. Any other row is left unchanged."""
    conn = db_module.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            updated = conn.execute(
                "UPDATE renders SET status = ?, error_message = ?, finished_at = ? "
                "WHERE id = ? AND status = ?",
                (STATUS_FAILED, message, _now(), render_id, STATUS_RUNNING),
            )
            conn.commit()
            return updated.rowcount == 1
        except Exception:
            conn.rollback()
            raise
    finally:
        conn.close()


def recover_running_renders() -> list[dict]:
    """Mark every running render failed after a restart. Returns id, job, and revision.

    Nothing in this process calls this. The render worker will use the list
    to delete partial folders. This function deletes no files.
    """
    conn = db_module.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            rows = conn.execute(
                "SELECT id, job_id, revision FROM renders WHERE status = ?",
                (STATUS_RUNNING,),
            ).fetchall()
            if rows:
                conn.execute(
                    "UPDATE renders SET status = ?, error_message = ?, finished_at = ? "
                    "WHERE status = ?",
                    (STATUS_FAILED, INTERRUPTED_MESSAGE, _now(), STATUS_RUNNING),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    finally:
        conn.close()
    return [
        {"id": row["id"], "job_id": row["job_id"], "revision": row["revision"]}
        for row in rows
    ]


def last_good_render(job_id: str) -> dict | None:
    """The parsed jobs.render_json, or None when the job or the column is empty."""
    if not isinstance(job_id, str) or job_id == "":
        return None
    conn = db_module.get_connection()
    try:
        row = conn.execute(
            "SELECT render_json FROM jobs WHERE id = ?", (job_id,)
        ).fetchone()
    finally:
        conn.close()
    if row is None or row["render_json"] is None:
        return None
    parsed = json.loads(row["render_json"])
    return parsed if isinstance(parsed, dict) else None
