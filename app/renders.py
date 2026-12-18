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
