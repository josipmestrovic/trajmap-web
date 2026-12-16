"""Delete idle sessions, and expired jobs with their files.

The worker calls cleanup_expired_sessions at start and on an interval.
run_cleanup deletes expired jobs first and then calls that same session
cleanup. The worker does not call run_cleanup yet.
Last activity is the newest of .last_seen, the session's job times, and the
newest file time in the folder. A session with a queued or running job is
kept, including a job that becomes queued or running while cleanup is
looking. A job queued in the milliseconds between that second check and
rmtree can keep its row after the files are gone; that window is accepted.
Each run also deletes rows whose session folder is already missing, except
queued and running. A database error is logged and tried again next time.
Queued and running rows are kept.
A session that cannot be deleted is logged and skipped, and its job
rows stay until the folder is gone. Every other status is deleted.
The database file is outside this walk. The sample matrix ships with the app.
"""

from __future__ import annotations

import logging
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config, db, jobs, sessions

logger = logging.getLogger("trajmap.retention")


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _mtime(path: Path) -> datetime | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    except OSError:
        return None


def _newest_mtime(folder: Path) -> datetime | None:
    newest = _mtime(folder)
    if not folder.is_dir():
        return newest
    for path in folder.rglob("*"):
        if path.is_symlink():
            continue
        modified = _mtime(path)
        if modified is not None and (newest is None or modified > newest):
            newest = modified
    return newest


def _job_times(session_id: str) -> list[datetime]:
    conn = db.get_connection()
    try:
        rows = conn.execute(
            "SELECT created_at, started_at, finished_at FROM jobs WHERE session_id = ?",
            (session_id,),
        ).fetchall()
    finally:
        conn.close()
    times = []
    for row in rows:
        for key in ("created_at", "started_at", "finished_at"):
            parsed = _parse_time(row[key])
            if parsed is not None:
                times.append(parsed)
    return times


def session_has_active_job(session_id: str) -> bool:
    """True when a job in this session is still queued or running."""
    conn = db.get_connection()
    try:
        row = conn.execute(
            "SELECT 1 FROM jobs WHERE session_id = ? AND status IN ('queued', 'running') LIMIT 1",
            (session_id,),
        ).fetchone()
    finally:
        conn.close()
    return row is not None


def session_last_activity(session_id: str, folder: Path) -> datetime | None:
    """Newest of .last_seen, job timestamps, and file times. None if unknown."""
    times = _job_times(session_id)
    last_seen = _mtime(folder / ".last_seen")
    if last_seen is not None:
        times.append(last_seen)
    folder_time = _newest_mtime(folder)
    if folder_time is not None:
        times.append(folder_time)
    if not times:
        return None
    return max(times)


def delete_session_jobs(session_id: str) -> None:
    """Drop every row except queued and running. A queued or running job stays."""
    conn = db.get_connection()
    try:
        conn.execute(
            "DELETE FROM jobs WHERE session_id = ? AND status NOT IN ('queued', 'running')",
            (session_id,),
        )
        conn.commit()
    finally:
        conn.close()


def delete_orphan_job_rows() -> None:
    """Delete idle rows whose session directory is already gone.

    Queued and running rows stay. A database error is logged so the next
    cleanup can try again.
    """
    try:
        conn = db.get_connection()
        try:
            rows = conn.execute(
                "SELECT DISTINCT session_id FROM jobs "
                "WHERE status NOT IN ('queued', 'running')"
            ).fetchall()
        finally:
            conn.close()
    except Exception:
        logger.exception("Could not list job rows for missing session folders.")
        return
    for row in rows:
        session_id = row["session_id"]
        if (config.SESSIONS_DIR / session_id).exists():
            continue
        try:
            delete_session_jobs(session_id)
        except Exception:
            logger.exception("Could not delete leftover rows for session %s.", session_id)


def cleanup_expired_sessions(now: datetime | None = None) -> list[str]:
    """Delete idle session folders and their job rows. Returns the ids removed."""
    delete_orphan_job_rows()
    moment = now or datetime.now(timezone.utc)
    cutoff = moment - timedelta(days=config.SESSION_RETENTION_DAYS)
    root = config.SESSIONS_DIR
    if not root.is_dir():
        return []
    root_resolved = root.resolve()
    removed = []
    for child in root.iterdir():
        if not child.is_dir() or child.is_symlink():
            continue
        try:
            resolved = child.resolve()
        except OSError:
            continue
        if root_resolved not in resolved.parents:
            continue
        session_id = child.name
        try:
            if session_has_active_job(session_id):
                continue
            activity = session_last_activity(session_id, child)
            if activity is None or activity >= cutoff:
                continue
            if session_has_active_job(session_id):
                continue
            shutil.rmtree(child)
        except OSError:
            logger.exception("Could not delete session %s.", session_id)
            continue
        delete_session_jobs(session_id)
        removed.append(session_id)
    return removed


# The upload route, the sample button, and analyze.js store session-relative
# paths with forward slashes, such as uploads/<file> and results/<job id>/<file>.
# A job request can still send backslashes or an absolute path.
_FILE_KEYS = (
    "topology_path",
    "trajectory_path",
    "csv_path",
    "shift_csv_path",
    "csv_path_a",
    "csv_path_b",
)


def _session_root(session_id: str) -> Path | None:
    """The real session directory, or None when the id is not one this app creates."""
    if not sessions.is_hex_id(session_id):
        return None
    base = config.SESSIONS_DIR.resolve()
    folder = base / session_id
    if folder.is_symlink():
        logger.error("Session %s is a symlink and was skipped.", session_id)
        return None
    if not folder.exists():
        return folder
    try:
        resolved = folder.resolve()
    except OSError:
        logger.exception("Could not resolve session %s.", session_id)
        return None
    if resolved.parent != base:
        logger.error("Session %s is outside the sessions directory.", session_id)
        return None
    return resolved


def _canonical_relative(session_id: str, raw: str) -> str | None:
    """Session-relative forward-slash path, or None when it leaves the session.

    Backslashes are slashes. An absolute path counts only when it resolves
    inside this session. `..` is rejected.
    """
    root = _session_root(session_id)
    if root is None or not isinstance(raw, str):
        return None
    text = raw.strip().replace("\\", "/")
    if not text:
        return None
    candidate = Path(raw.strip())
    looks_absolute = candidate.is_absolute() or text.startswith("/")
    if looks_absolute:
        try:
            resolved = candidate.resolve()
        except OSError:
            return None
        if root != resolved and root not in resolved.parents:
            return None
        return resolved.relative_to(root).as_posix()
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return None
    return "/".join(parts)


def _input_paths(job: dict) -> list[str] | None:
    """Normalized file paths from the dispatcher keys, or None if one escapes."""
    params = job.get("params") or {}
    raws: list[str] = []
    for key in _FILE_KEYS:
        value = params.get(key)
        if isinstance(value, str):
            raws.append(value)
    listed = params.get("csv_paths", [])
    if listed is None:
        listed = []
    if not isinstance(listed, list):
        return None
    raws.extend(value for value in listed if isinstance(value, str))
    if any(not isinstance(value, str) for value in listed):
        return None
    relative: list[str] = []
    for raw in raws:
        canonical = _canonical_relative(job["session_id"], raw)
        if canonical is None:
            return None
        relative.append(canonical)
    return relative


def _protected(session_id: str, relative: str, live: set[tuple[str, str]]) -> bool:
    """True when a live job in this session names this path or a file inside it."""
    prefix = relative.rstrip("/") + "/"
    for owner, path in live:
        if owner == session_id and (path == relative or path.startswith(prefix)):
            return True
    return False


def _remove_file(path: Path, root: Path) -> bool:
    """Unlink a file or a symlink. A missing path is already done.

    A symlink is removed as a link and is not followed. A directory is refused.
    """
    if path.is_symlink():
        try:
            path.unlink()
        except OSError:
            logger.exception("Could not delete symlink %s.", path)
            return False
        return True
    if not path.exists():
        return True
    if not path.is_file():
        logger.error("Could not delete %s because it is not a file.", path)
        return False
    try:
        resolved = path.resolve()
    except OSError:
        logger.exception("Could not resolve %s.", path)
        return False
    if root != resolved and root not in resolved.parents:
        logger.error("Refusing to delete %s because it is outside the session.", path)
        return False
    try:
        path.unlink()
    except OSError:
        logger.exception("Could not delete %s.", path)
        return False
    return True


def _remove_empty_dir(folder: Path, root: Path) -> bool:
    """Remove a real empty directory under root. A missing directory is done."""
    if folder.is_symlink():
        logger.error("Refusing to remove symlink directory %s.", folder)
        return False
    if not folder.exists():
        return True
    if not folder.is_dir() or any(folder.iterdir()):
        return True
    try:
        resolved = folder.resolve()
    except OSError:
        logger.exception("Could not resolve %s.", folder)
        return False
    if root != resolved and root not in resolved.parents:
        logger.error("Refusing to remove %s because it is outside the session.", folder)
        return False
    try:
        folder.rmdir()
    except OSError:
        logger.exception("Could not remove %s.", folder)
        return False
    return True


def _delete_unprotected(
    path: Path,
    root: Path,
    session_id: str,
    relative: str,
    live: set[tuple[str, str]],
) -> tuple[bool, bool]:
    """Delete path when no live job needs it. Returns (ok, kept something)."""
    if path.is_symlink():
        if _protected(session_id, relative, live):
            return True, True
        return _remove_file(path, root), False
    if not path.exists():
        return True, False
    if path.is_file():
        if _protected(session_id, relative, live):
            return True, True
        return _remove_file(path, root), False
    if not path.is_dir():
        logger.error("Could not delete %s.", path)
        return False, False
    ok = True
    kept = False
    for child in list(path.iterdir()):
        child_ok, child_kept = _delete_unprotected(
            child, root, session_id, f"{relative}/{child.name}", live
        )
        ok = ok and child_ok
        kept = kept or child_kept
    if not ok or kept or any(path.iterdir()):
        return ok, True if kept or any(path.iterdir()) else False
    return _remove_empty_dir(path, root), False


def _delete_owned_results(
    job: dict, root: Path, live: set[tuple[str, str]]
) -> bool:
    folder = root / "results" / job["id"]
    if folder.is_symlink():
        logger.error("Job %s results folder is a symlink and was left in place.", job["id"])
        return False
    if not folder.exists():
        return True
    ok, _kept = _delete_unprotected(
        folder, root, job["session_id"], f"results/{job['id']}", live
    )
    return ok


def _delete_uploads(
    job: dict, root: Path, paths: list[str], live: set[tuple[str, str]]
) -> bool:
    for relative in paths:
        if not relative.startswith("uploads/"):
            continue
        if _protected(job["session_id"], relative, live):
            continue
        path = root.joinpath(*relative.split("/"))
        if not _remove_file(path, root):
            return False
    return True


def _delete_orphan_results(
    job: dict,
    root: Path,
    paths: list[str],
    live: set[tuple[str, str]],
    remaining_ids: set[str],
) -> bool:
    """Delete a result file whose owner row is already gone and nobody live needs it."""
    for relative in paths:
        if not relative.startswith("results/"):
            continue
        owner, separator, _name = relative[len("results/"):].partition("/")
        if not separator or not sessions.is_hex_id(owner):
            logger.error("Job %s references a result path that is not a job id.", job["id"])
            return False
        if owner == job["id"] or owner in remaining_ids:
            continue
        if _protected(job["session_id"], relative, live):
            continue
        path = root.joinpath(*relative.split("/"))
        if not _remove_file(path, root):
            return False
        if not _remove_empty_dir(root / "results" / owner, root):
            return False
    return True


def _delete_handoff(job_id: str) -> bool:
    """Delete data/job-results/<job_id>.json. This is not under the sessions directory."""
    if not sessions.is_hex_id(job_id):
        return False
    directory = (config.DATA_DIR / "job-results").resolve()
    path = directory / f"{job_id}.json"
    if path.is_symlink():
        try:
            path.unlink()
        except OSError:
            logger.exception("Could not delete result symlink %s.", path)
            return False
        return True
    if not path.exists():
        return True
    try:
        resolved = path.resolve()
    except OSError:
        logger.exception("Could not resolve %s.", path)
        return False
    if resolved.parent != directory or not resolved.is_file():
        logger.error("Refusing to delete %s.", path)
        return False
    try:
        path.unlink()
    except OSError:
        logger.exception("Could not delete %s.", path)
        return False
    return True


def _delete_job_files(
    job: dict, live: set[tuple[str, str]], remaining_ids: set[str]
) -> bool:
    """Delete this job's files. False leaves the row for the next run."""
    root = _session_root(job["session_id"])
    paths = _input_paths(job)
    if root is None or paths is None:
        logger.error("Job %s was left in place because a path is outside its session.", job["id"])
        return False
    if not _delete_owned_results(job, root, live):
        return False
    if not _delete_uploads(job, root, paths, live):
        return False
    if not _delete_orphan_results(job, root, paths, live, remaining_ids):
        return False
    return _delete_handoff(job["id"])


def _drop_row(job: dict) -> bool:
    """Delete the job row. A token is hashed in the same transaction.

    A row with no token is still deleted. There is nothing to hash, so no
    tombstone is written. Migration backfills a token, and create_job always
    writes one. The column is nullable, so a row inserted past create_job can
    still have none.
    """
    token = job.get("token")
    conn = db.get_connection()
    previous = conn.isolation_level
    conn.isolation_level = None
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            if isinstance(token, str) and token:
                conn.execute(
                    "INSERT OR IGNORE INTO tombstones "
                    "(token_hash, expired_at, deleted_at) VALUES (?, ?, ?)",
                    (
                        jobs.token_hash(token),
                        job.get("expires_at") or "",
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )
            else:
                logger.warning(
                    "Job %s has no token. Its row is deleted and no tombstone is written.",
                    job["id"],
                )
            deleted = conn.execute("DELETE FROM jobs WHERE id = ?", (job["id"],))
            if deleted.rowcount != 1:
                conn.execute("ROLLBACK")
                logger.error("Job %s was not deleted.", job["id"])
                return False
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            logger.exception("Could not delete job %s.", job.get("id"))
            return False
    finally:
        conn.isolation_level = previous
        conn.close()
    return True


def _load_jobs() -> list[dict]:
    conn = db.get_connection()
    try:
        rows = conn.execute("SELECT * FROM jobs").fetchall()
    finally:
        conn.close()
    return [jobs._row_to_dict(row) for row in rows]


def expire_jobs(now=None, dry_run: bool = False) -> list[str]:
    """Delete every job whose effective_status is expired, and return those ids.

    The decision is made in Python. A missing expiry is not expired, and a
    running job is never expired. dry_run deletes nothing and still returns
    the ids. A job whose files cannot be deleted keeps its row.
    """
    loaded = _load_jobs()
    live: set[tuple[str, str]] = set()
    expired: list[dict] = []
    remaining: set[str] = set()
    for job in loaded:
        if not sessions.is_hex_id(job["id"]) or not sessions.is_hex_id(job["session_id"]):
            logger.error("Job %s has an id that is not 32 hex characters.", job.get("id"))
            continue
        remaining.add(job["id"])
        if jobs.effective_status(job, now=now) == jobs.STATUS_EXPIRED:
            expired.append(job)
            continue
        paths = _input_paths(job)
        if paths is None:
            continue
        for relative in paths:
            live.add((job["session_id"], relative))
    chosen = [job["id"] for job in expired if _input_paths(job) is not None]
    if dry_run:
        return chosen
    deleted: list[str] = []
    for job in expired:
        if job["id"] not in chosen:
            continue
        if not _delete_job_files(job, live, remaining):
            logger.error("Job %s was left in place because a file could not be deleted.", job["id"])
            continue
        if not _drop_row(job):
            continue
        remaining.discard(job["id"])
        deleted.append(job["id"])
    return deleted


def run_cleanup(now=None, dry_run: bool = False) -> list[str]:
    """Delete expired jobs, then idle sessions. A failed step does not stop the next.

    dry_run lists the expired job ids and does not call the session cleanup,
    because that cleanup has no dry run and would delete.
    """
    deleted: list[str] = []
    try:
        deleted = expire_jobs(now, dry_run=dry_run)
    except Exception:
        logger.exception("Could not delete expired jobs.")
    if not dry_run:
        try:
            cleanup_expired_sessions(now if isinstance(now, datetime) else None)
        except Exception:
            logger.exception("Session cleanup failed.")
    return deleted
