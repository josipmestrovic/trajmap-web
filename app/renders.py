"""Render requests stored beside jobs.

This module only stores rows. It does not check that the job is a map or a
shift, and it does not delete files. A missing job is reported before insert.
The foreign key remains the backstop. An example preview has no job id. Its
pair is example_key and preview_id, and that pair expires after
TRAJMAP_SAMPLE_PREVIEW_TTL_HOURS counted from its newest created_at.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from . import config
from . import db as db_module

PREVIEW_ANALYSES = ("map", "shift", "average")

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


def _require_preview_ids(example_key, preview_id) -> tuple[str, str]:
    from .sessions import is_hex_id

    if example_key not in PREVIEW_ANALYSES:
        raise ValueError("This example does not support rendering.")
    if not is_hex_id(preview_id):
        raise ValueError("Preview was not found.")
    return example_key, preview_id


def _as_utc(now=None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if isinstance(now, datetime):
        if now.tzinfo is None:
            return now.replace(tzinfo=timezone.utc)
        return now
    parsed = datetime.fromisoformat(str(now))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def preview_pair_expired(example_key, preview_id, now=None) -> bool:
    """True when this preview pair has no row, or its newest row is past the TTL."""
    if example_key not in PREVIEW_ANALYSES:
        return True
    from .sessions import is_hex_id

    if not is_hex_id(preview_id):
        return True
    conn = db_module.get_connection()
    try:
        newest = conn.execute(
            "SELECT MAX(created_at) FROM renders "
            "WHERE job_id IS NULL AND example_key = ? AND preview_id = ?",
            (example_key, preview_id),
        ).fetchone()[0]
    finally:
        conn.close()
    if not newest:
        return True
    try:
        created = datetime.fromisoformat(newest)
    except (TypeError, ValueError):
        return True
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    cutoff = _as_utc(now) - timedelta(hours=config.SAMPLE_PREVIEW_TTL_HOURS)
    return created < cutoff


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


def forget_expired_preview(example_key, preview_id) -> list[int]:
    """Delete an expired preview pair that is not running. Returns deleted revisions.

    The expiry check and the delete happen in one write transaction, so a
    newer row inserted by another request is left alone. A later request
    must not revive an old finished revision by writing a fresh created_at
    onto the same pair.
    """
    try:
        example_key, preview_id = _require_preview_ids(example_key, preview_id)
    except ValueError:
        return []
    conn = db_module.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            newest = conn.execute(
                "SELECT MAX(created_at) FROM renders "
                "WHERE job_id IS NULL AND example_key = ? AND preview_id = ?",
                (example_key, preview_id),
            ).fetchone()[0]
            if not newest:
                conn.commit()
                return []
            try:
                created = datetime.fromisoformat(newest)
            except (TypeError, ValueError):
                created = None
            if created is not None and created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            cutoff = _as_utc() - timedelta(hours=config.SAMPLE_PREVIEW_TTL_HOURS)
            if created is not None and created >= cutoff:
                conn.commit()
                return []
            running = conn.execute(
                "SELECT 1 FROM renders WHERE job_id IS NULL AND example_key = ? "
                "AND preview_id = ? AND status = ?",
                (example_key, preview_id, STATUS_RUNNING),
            ).fetchone()
            if running is not None:
                conn.commit()
                return []
            rows = conn.execute(
                "SELECT revision FROM renders WHERE job_id IS NULL AND example_key = ? "
                "AND preview_id = ?",
                (example_key, preview_id),
            ).fetchall()
            conn.execute(
                "DELETE FROM renders WHERE job_id IS NULL AND example_key = ? "
                "AND preview_id = ?",
                (example_key, preview_id),
            )
            conn.commit()
            return [int(row["revision"]) for row in rows]
        except Exception:
            conn.rollback()
            raise
    finally:
        conn.close()


def request_preview(example_key, preview_id, params: dict) -> int:
    """Store a queued preview and return its revision. The first revision is 1.

    Older queued previews of this same pair become superseded. A running
    preview is left as it is. A bad analysis or preview id is ValueError.
    An expired pair is removed first, so the new request starts at 1.
    """
    example_key, preview_id = _require_preview_ids(example_key, preview_id)
    forget_expired_preview(example_key, preview_id)
    payload = json.dumps(params)
    conn = db_module.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            revision = conn.execute(
                "SELECT COALESCE(MAX(revision), 0) + 1 FROM renders "
                "WHERE job_id IS NULL AND example_key = ? AND preview_id = ?",
                (example_key, preview_id),
            ).fetchone()[0]
            conn.execute(
                "UPDATE renders SET status = ?, finished_at = ? "
                "WHERE job_id IS NULL AND example_key = ? AND preview_id = ? "
                "AND status = ?",
                (STATUS_SUPERSEDED, _now(), example_key, preview_id, STATUS_QUEUED),
            )
            conn.execute(
                "INSERT INTO renders "
                "(job_id, revision, params_json, status, created_at, example_key, preview_id) "
                "VALUES (NULL, ?, ?, ?, ?, ?, ?)",
                (int(revision), payload, STATUS_QUEUED, _now(), example_key, preview_id),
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

    A row with no job id and no preview pair is not counted. A queued
    render whose job has expired is not counted. A queued preview whose
    pair has expired is not counted. This read and the later insert are
    not one transaction, so concurrent requests can go a few past the cap.
    """
    from . import jobs

    conn = db_module.get_connection()
    try:
        rows = conn.execute(
            "SELECT job_id, example_key, preview_id FROM renders WHERE status = ?",
            (STATUS_QUEUED,),
        ).fetchall()
        count = 0
        for row in rows:
            if row["job_id"]:
                job_row = conn.execute(
                    "SELECT * FROM jobs WHERE id = ?", (row["job_id"],)
                ).fetchone()
                if job_row is None:
                    continue
                job = jobs._row_to_dict(job_row)
                if jobs.effective_status(job, now=now) == jobs.STATUS_EXPIRED:
                    continue
                count += 1
                continue
            if row["example_key"] and row["preview_id"]:
                if preview_pair_expired(row["example_key"], row["preview_id"], now=now):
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


def latest_preview(example_key, preview_id) -> dict | None:
    """The highest revision for this preview pair, or None when it has expired."""
    try:
        example_key, preview_id = _require_preview_ids(example_key, preview_id)
    except ValueError:
        return None
    if preview_pair_expired(example_key, preview_id):
        return None
    conn = db_module.get_connection()
    try:
        row = conn.execute(
            "SELECT * FROM renders WHERE job_id IS NULL AND example_key = ? "
            "AND preview_id = ? ORDER BY revision DESC LIMIT 1",
            (example_key, preview_id),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return _row_to_dict(row)


def last_good_preview(example_key, preview_id) -> dict | None:
    """The highest finished revision of an unexpired preview pair, or None."""
    try:
        example_key, preview_id = _require_preview_ids(example_key, preview_id)
    except ValueError:
        return None
    if preview_pair_expired(example_key, preview_id):
        return None
    conn = db_module.get_connection()
    try:
        row = conn.execute(
            "SELECT * FROM renders WHERE job_id IS NULL AND example_key = ? "
            "AND preview_id = ? AND status = ? ORDER BY revision DESC LIMIT 1",
            (example_key, preview_id, STATUS_FINISHED),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return _row_to_dict(row)


def claim_next_render(now=None) -> dict | None:
    """Take the oldest queued render that is still allowed to start.

    An expired job leaves its render queued. An expired preview pair does
    the same. A row with no job id and no preview pair is skipped. The
    returned row is running and includes started_at.
    """
    from . import jobs

    conn = db_module.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            rows = conn.execute(
                "SELECT * FROM renders WHERE status = ? ORDER BY created_at, id",
                (STATUS_QUEUED,),
            ).fetchall()
            chosen = None
            for row in rows:
                if row["job_id"]:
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
                if not row["example_key"] or not row["preview_id"]:
                    continue
                if preview_pair_expired(row["example_key"], row["preview_id"], now=now):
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
            if job_id:
                newer = conn.execute(
                    "SELECT 1 FROM renders WHERE job_id = ? AND revision > ?",
                    (job_id, revision),
                ).fetchone()
            else:
                newer = conn.execute(
                    "SELECT 1 FROM renders WHERE job_id IS NULL AND example_key = ? "
                    "AND preview_id = ? AND revision > ?",
                    (row["example_key"], row["preview_id"], revision),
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
            if job_id:
                previous = conn.execute(
                    "SELECT MAX(revision) FROM renders "
                    "WHERE job_id = ? AND status = ? AND id != ?",
                    (job_id, STATUS_FINISHED, render_id),
                ).fetchone()[0]
            else:
                previous = conn.execute(
                    "SELECT MAX(revision) FROM renders "
                    "WHERE job_id IS NULL AND example_key = ? AND preview_id = ? "
                    "AND status = ? AND id != ?",
                    (row["example_key"], row["preview_id"], STATUS_FINISHED, render_id),
                ).fetchone()[0]
            conn.execute(
                "UPDATE renders SET status = ?, finished_at = ? WHERE id = ?",
                (STATUS_FINISHED, _now(), render_id),
            )
            if job_id:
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
                "SELECT id, job_id, revision, example_key, preview_id "
                "FROM renders WHERE status = ?",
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
        {
            "id": row["id"],
            "job_id": row["job_id"],
            "revision": row["revision"],
            "example_key": row["example_key"],
            "preview_id": row["preview_id"],
        }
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
