"""Delete session directories that have been idle past the retention period.

The worker calls cleanup_expired_sessions at start and on an interval.
Last activity is the newest of .last_seen, the session's job times, and the
newest file time in the folder. A session with a queued or running job is
kept, including a job that becomes queued or running while cleanup is
looking. The folder is moved aside and checked again before the slow
delete, so a job queued during that delete keeps the directory it creates.
A session that cannot be deleted is logged and skipped, and its job rows
stay until the folder is gone. Only finished and failed rows are deleted.
data/sample and the database file are outside this walk.
"""

from __future__ import annotations

import logging
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config, db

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
    """Drop finished and failed rows. A queued or running job stays."""
    conn = db.get_connection()
    try:
        conn.execute(
            "DELETE FROM jobs WHERE session_id = ? AND status NOT IN ('queued', 'running')",
            (session_id,),
        )
        conn.commit()
    finally:
        conn.close()


def cleanup_expired_sessions(now: datetime | None = None) -> list[str]:
    """Delete idle session folders and their job rows. Returns the ids removed."""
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
        if session_id.endswith(".deleting"):
            _restore_or_drop_trash(child)
            continue
        try:
            if session_has_active_job(session_id):
                continue
            activity = session_last_activity(session_id, child)
            if activity is None or activity >= cutoff:
                continue
            if session_has_active_job(session_id):
                continue
            trash = child.with_name(session_id + ".deleting")
            if trash.exists():
                shutil.rmtree(trash)
            child.rename(trash)
            if session_has_active_job(session_id):
                trash.rename(child)
                continue
            shutil.rmtree(trash)
        except OSError:
            logger.exception("Could not delete session %s.", session_id)
            continue
        delete_session_jobs(session_id)
        removed.append(session_id)
    return removed


def _restore_or_drop_trash(trash: Path) -> None:
    """Finish or undo a delete that stopped after the folder was moved aside."""
    session_id = trash.name[: -len(".deleting")]
    original = trash.with_name(session_id)
    try:
        if session_has_active_job(session_id) and not original.exists():
            trash.rename(original)
            return
        if session_has_active_job(session_id):
            return
        shutil.rmtree(trash)
    except OSError:
        logger.exception("Could not finish deleting session %s.", session_id)
