"""Delete expired jobs, unused uploads, empty session folders, and expired example previews.

The worker calls run_cleanup at start and on an interval. That deletes
expired jobs first, then uploads no remaining job uses, then a session
folder with no job row and no file younger than the upload TTL, then
tombstones older than the configured number of days. A queued or running
job is kept, and so is a job whose render is still running, along with
the files that render reads. That includes one that becomes queued or
running while cleanup is looking. Immediately before each expired job's
files are deleted, the live references are read again, so a job stored
after the first snapshot keeps the files it now names.
Each run also deletes rows whose session folder is already missing, except
queued and running. A database error is logged and tried again next time.
A session that cannot be deleted is logged and skipped.
The database file is outside this walk. The sample matrix ships with the app.
Example previews live under data/sample-previews/. An analysis folder is
deleted when that visitor's preview of that analysis is past
TRAJMAP_SAMPLE_PREVIEW_TTL_HOURS, unless a render of that pair is still
running. A folder with no database row is deleted when it is older than
that same TTL. The visitor folder is removed once it is empty. Catalog
files and published examples are not part of this walk.
A .meta.json beside an upload is kept while that upload is still referenced,
deleted with the upload, and swept once the upload is already gone.
"""

from __future__ import annotations

import logging
import os
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config, db, jobs, sessions

logger = logging.getLogger("trajmap.retention")


def _directory_times(root: Path) -> list[tuple[Path, float, float]]:
    """Times of this session's directories, taken before any file is deleted."""
    recorded = []
    if not root.is_dir() or root.is_symlink():
        return recorded
    paths = [root]
    try:
        paths.extend(path for path in root.rglob("*"))
    except OSError:
        logger.exception("Could not list %s before deleting job files.", root)
    for path in paths:
        if path.is_symlink() or not path.is_dir():
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        recorded.append((path, stat.st_atime, stat.st_mtime))
    return recorded


def _restore_directory_times(recorded: list[tuple[Path, float, float]]) -> None:
    """Put directory times back. Unlinking a file would otherwise look like activity."""
    for path, atime, mtime in recorded:
        if path.is_symlink() or not path.is_dir():
            continue
        try:
            os.utime(path, (atime, mtime))
        except OSError:
            logger.exception("Could not restore the time on %s.", path)


def delete_session_jobs(session_id: str) -> None:
    """Drop every row except queued and running. A queued or running job stays.

    A finished job with a render still running stays too, so cleanup does not
    remove the matrix while that render is drawing it.
    """
    conn = db.get_connection()
    try:
        conn.execute(
            "DELETE FROM jobs WHERE session_id = ? AND status NOT IN ('queued', 'running') "
            "AND id NOT IN (SELECT job_id FROM renders WHERE status = 'running' "
            "AND job_id IS NOT NULL)",
            (session_id,),
        )
        conn.commit()
    finally:
        conn.close()


def delete_orphan_job_rows() -> None:
    """Delete rows that are not queued or running when the session folder is already gone.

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


# The upload route, the sample button, and analyze.js store session-relative
# paths with forward slashes, such as uploads/<file> and results/<job id>/<file>.
# A job request can still send backslashes, an absolute path, or `..`.
# Keys the dispatcher reads. matrix2shift and shift2graph stay so a stored
# row still protects its upload. csv_from_job is a parent job id, not a path,
# so it is not listed here. expire_jobs keeps that parent's matrix instead.
_PATHS_BY_FUNCTION = {
    "preprocess": ("topology_path", "trajectory_path"),
    "validate_csv": ("csv_path",),
    "matrix2map": ("csv_path",),
    "matrix2shift": ("csv_path",),
    "shift2graph": ("shift_csv_path",),
    "shift": ("csv_path",),
    "matrix_average": ("csv_paths",),
    "matrix_subtract": ("csv_path_a", "csv_path_b"),
}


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
    except (OSError, RuntimeError):
        logger.exception("Could not resolve session %s.", session_id)
        return None
    if resolved.parent != base:
        logger.error("Session %s is outside the sessions directory.", session_id)
        return None
    return resolved


def _canonical_relative(session_id: str, raw: str) -> str | None:
    """Session-relative forward-slash path, or None when it leaves the session.

    Backslashes become slashes first, so a path stored on Windows names the
    same file when this runs on Linux. The rest matches
    sessions.resolve_within_session: join onto the session directory and
    resolve. `uploads/x/../a.csv` stays inside and becomes `uploads/a.csv`.
    A path that resolves outside, or that cannot be resolved, is rejected.
    A symlink loop raises RuntimeError and is rejected the same way.
    """
    root = _session_root(session_id)
    if root is None or not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip().replace("\\", "/")
    try:
        candidate = (root / text).resolve()
    except (OSError, ValueError, RuntimeError):
        return None
    if root != candidate and root not in candidate.parents:
        return None
    try:
        relative = candidate.relative_to(root).as_posix()
    except ValueError:
        return None
    return relative or None


def _raw_paths(job: dict) -> list[str]:
    """Path strings this function reads, before they are normalized."""
    params = job.get("params") or {}
    raws: list[str] = []
    for key in _PATHS_BY_FUNCTION.get(job.get("function") or "", ()):
        value = params.get(key)
        if key == "csv_paths":
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, str):
                        raws.append(item)
                    elif isinstance(item, dict):
                        continue
                    else:
                        logger.warning(
                            "Job %s has a csv_paths entry that is not a path.",
                            job.get("id"),
                        )
            elif value is not None:
                logger.warning("Job %s has a csv_paths value that is not a list.", job.get("id"))
            continue
        if isinstance(value, str):
            raws.append(value)
        elif isinstance(value, dict):
            continue
        elif value is not None:
            logger.warning("Job %s has a %s value that is not a path.", job.get("id"), key)
    return raws


def _lexical_relative(raw: str) -> str | None:
    """Session-relative path with `..` folded. Does not follow a symlink."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    parts: list[str] = []
    for part in raw.strip().replace("\\", "/").split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return None
            parts.pop()
            continue
        parts.append(part)
    relative = "/".join(parts)
    return relative or None


def _input_paths(job: dict) -> list[str]:
    """Paths this function reads, normalized. A bad path is logged and skipped.

    One bad path does not drop the valid ones. A key the dispatcher does not
    read for this function is ignored.
    """
    relative: list[str] = []
    for raw in _raw_paths(job):
        canonical = _canonical_relative(job["session_id"], raw)
        if canonical is None:
            logger.warning(
                "Job %s path %s is outside its session and was skipped.",
                job.get("id"),
                raw,
            )
            continue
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
    except (OSError, RuntimeError):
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
    except (OSError, RuntimeError):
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


_SIDECAR_SUFFIX = ".meta.json"


def _sidecar_relative(relative: str) -> str:
    return f"{relative}{_SIDECAR_SUFFIX}"


def _sidecar_owner(relative: str) -> str | None:
    """The upload path a sidecar describes, or None for a normal file."""
    if relative.endswith(_SIDECAR_SUFFIX):
        return relative[: -len(_SIDECAR_SUFFIX)]
    return None


def _delete_uploads(
    job: dict, root: Path, paths: list[str], live: set[tuple[str, str]]
) -> bool:
    """Delete this job's uploads and the sidecar beside each one.

    A sidecar is removed only when the upload itself is removed. Another
    live job that still names the upload keeps both.
    """
    for relative in paths:
        if not relative.startswith("uploads/"):
            continue
        if _protected(job["session_id"], relative, live):
            continue
        path = root.joinpath(*relative.split("/"))
        if not _remove_file(path, root):
            return False
        sidecar_rel = _sidecar_relative(relative)
        if _protected(job["session_id"], sidecar_rel, live):
            continue
        sidecar = root.joinpath(*sidecar_rel.split("/"))
        if not _remove_file(sidecar, root):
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
            logger.warning(
                "Job %s references %s, which is not one job's result, and it was left alone.",
                job["id"],
                relative,
            )
            continue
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
    """Delete this job's files. False leaves the row for the next run.

    A path that does not resolve inside the session is skipped. Only an
    OSError while deleting a real file keeps the row.
    """
    root = _session_root(job["session_id"])
    if root is None:
        logger.error("Job %s was left in place because its session could not be resolved.", job["id"])
        return False
    paths = _input_paths(job)
    if not _delete_owned_results(job, root, live):
        return False
    if not _delete_uploads(job, root, paths, live):
        return False
    if not _delete_orphan_results(job, root, paths, live, remaining_ids):
        return False
    return _delete_handoff(job["id"])


def _drop_row(job: dict) -> bool:
    """Delete the job row. A token is hashed in the same transaction.

    A row with no token is still deleted. A job whose render is still running
    is not deleted. There is nothing to hash, so no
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
            drawing = conn.execute(
                "SELECT 1 FROM renders WHERE job_id = ? AND status = 'running'",
                (job["id"],),
            ).fetchone()
            if drawing is not None:
                conn.execute("ROLLBACK")
                logger.info("Job %s was kept because a render is still running.", job["id"])
                return False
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


def _child_still_needs_parent(job: dict, children: dict[str, list[dict]], now) -> bool:
    """True when a child that has not expired still reads this job's matrix.

    Queued, running, and finished count. A running child stays in that set
    after the shared expiry, because a running job is never expired. An
    expired child whose render is still drawing counts too, so its parent's
    matrix stays.
    """
    for child in children.get(job["id"], ()):
        if jobs.effective_status(child, now=now) in (
            jobs.STATUS_QUEUED,
            jobs.STATUS_RUNNING,
            jobs.STATUS_FINISHED,
        ):
            return True
        if _render_still_running(child["id"]):
            return True
    return False


def _render_still_running(job_id: str) -> bool:
    """True when this job has a render the render worker is still drawing."""
    conn = db.get_connection()
    try:
        row = conn.execute(
            "SELECT 1 FROM renders WHERE job_id = ? AND status = 'running'",
            (job_id,),
        ).fetchone()
    finally:
        conn.close()
    return row is not None


def _protection_sets(now=None) -> tuple[set[tuple[str, str]], set[str]]:
    """Paths a job this run must not delete, and the ids still in the table.

    Called again immediately before each expired job's files are deleted,
    so a job stored after the first snapshot still protects its files.
    """
    live: set[tuple[str, str]] = set()
    remaining: set[str] = set()
    for job in _load_jobs():
        if not sessions.is_hex_id(job["id"]) or not sessions.is_hex_id(job["session_id"]):
            continue
        remaining.add(job["id"])
        if jobs.effective_status(job, now=now) == jobs.STATUS_EXPIRED:
            if _render_still_running(job["id"]):
                for relative in _input_paths(job):
                    live.add((job["session_id"], relative))
            continue
        for relative in _input_paths(job):
            live.add((job["session_id"], relative))
    return live, remaining


def expire_jobs(now=None, dry_run: bool = False) -> list[str]:
    """Delete every job whose effective_status is expired, and return those ids.

    The decision is made in Python. A missing expiry is not expired, and a
    running job is never expired. A parent whose child is queued, running,
    or finished is left for this pass, so its matrix.csv is still there
    while that child reads it. A job with a render still running is left
    too, and so are the files that render reads, including a parent matrix.
    dry_run deletes nothing and returns the same ids a real run would try.
    A path outside the session does not keep the row. A file that cannot
    be deleted does. Directory times are put
    back after the deletes, so this pass is not session activity.
    """
    loaded = _load_jobs()
    live: set[tuple[str, str]] = set()
    expired: list[dict] = []
    remaining: set[str] = set()
    children: dict[str, list[dict]] = {}
    for job in loaded:
        parent_id = job.get("parent_job_id")
        if isinstance(parent_id, str) and parent_id:
            children.setdefault(parent_id, []).append(job)
        if not sessions.is_hex_id(job["id"]) or not sessions.is_hex_id(job["session_id"]):
            logger.error("Job %s has an id that is not 32 hex characters.", job.get("id"))
            continue
        remaining.add(job["id"])
        if jobs.effective_status(job, now=now) == jobs.STATUS_EXPIRED:
            if _render_still_running(job["id"]):
                for relative in _input_paths(job):
                    live.add((job["session_id"], relative))
            else:
                expired.append(job)
            continue
        for relative in _input_paths(job):
            live.add((job["session_id"], relative))
    expired = [
        job for job in expired
        if not _child_still_needs_parent(job, children, now)
        and not _render_still_running(job["id"])
    ]
    if dry_run:
        return [job["id"] for job in expired]
    recorded: list[tuple[Path, float, float]] = []
    seen: set[Path] = set()
    for job in expired:
        root = _session_root(job["session_id"])
        if root is None or root in seen:
            continue
        seen.add(root)
        recorded.extend(_directory_times(root))
    deleted: list[str] = []
    try:
        for job in expired:
            live, remaining = _protection_sets(now)
            if not _delete_job_files(job, live, remaining):
                logger.error("Job %s was left in place because a file could not be deleted.", job["id"])
                continue
            if not _drop_row(job):
                continue
            deleted.append(job["id"])
    finally:
        _restore_directory_times(recorded)
    return deleted


def _as_utc(now) -> datetime:
    if isinstance(now, datetime):
        if now.tzinfo is None:
            return now.replace(tzinfo=timezone.utc)
        return now.astimezone(timezone.utc)
    return datetime.now(timezone.utc)


def _is_older_than(path: Path, now: datetime, hours: int) -> bool:
    """True when the path's own time is at least `hours` before now. Never follows a link."""
    try:
        modified = datetime.fromtimestamp(path.lstat().st_mtime, timezone.utc)
    except OSError:
        logger.exception("Could not read the time of %s.", path)
        return False
    return modified + timedelta(hours=hours) <= now


def _upload_refs(now: datetime) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    """Paths a job this run will not delete, as written and as resolved.

    The first set does not follow a symlink, so a link matches its own name.
    The second set is the resolved file. A `..` through a symlink is not the
    same file as the folded text, so only the resolved set protects a real file.
    """
    lexical: set[tuple[str, str]] = set()
    canonical: set[tuple[str, str]] = set()
    for job in _load_jobs():
        session_id = job.get("session_id") or ""
        if not sessions.is_hex_id(job.get("id") or "") or not sessions.is_hex_id(session_id):
            continue
        if (
            jobs.effective_status(job, now=now) == jobs.STATUS_EXPIRED
            and not _render_still_running(job["id"])
        ):
            continue
        for raw in _raw_paths(job):
            written = _lexical_relative(raw)
            if written and written.startswith("uploads/"):
                lexical.add((session_id, written))
            resolved = _canonical_relative(session_id, raw)
            if resolved and resolved.startswith("uploads/"):
                canonical.add((session_id, resolved))
    return lexical, canonical


def sweep_orphan_uploads(now=None, dry_run: bool = False) -> list[str]:
    """Delete upload files older than the TTL that no remaining job names.

    A symlink is never followed, and its target is never deleted because of
    the link.     The link stays when a remaining job names that symlink path or
    names the file it points to. A young link stays too. A symlink loop does
    not stop the sweep: the link is removed when it is old and unnamed, and
    kept when it is young or named. A path that resolves outside the session
    is logged and left alone. Directory times are put back so this deletion
    is not session activity. A .meta.json stays while the upload it describes
    is still referenced, and it is swept when that upload is already gone.
    """
    moment = _as_utc(now)
    hours = config.ORPHAN_UPLOAD_TTL_HOURS
    lexical, canonical = _upload_refs(moment)
    doomed: list[str] = []
    recorded: list[tuple[Path, float, float]] = []
    root_dir = config.SESSIONS_DIR
    if not root_dir.is_dir():
        return doomed
    for child in list(root_dir.iterdir()):
        if not sessions.is_hex_id(child.name) or child.is_symlink() or not child.is_dir():
            continue
        root = _session_root(child.name)
        if root is None:
            continue
        uploads = root / "uploads"
        if uploads.is_symlink() or not uploads.is_dir():
            continue
        recorded.extend(_directory_times(root))
        try:
            candidates = list(uploads.rglob("*"))
        except OSError:
            logger.exception("Could not list uploads for session %s.", child.name)
            continue
        for path in candidates:
            if not path.is_symlink() and not path.is_file():
                continue
            if not path.is_symlink():
                try:
                    resolved = path.resolve()
                except (OSError, ValueError, RuntimeError):
                    logger.warning("Could not resolve %s and it was left alone.", path)
                    continue
                if root != resolved and root not in resolved.parents:
                    logger.warning("%s is outside its session and was left alone.", path)
                    continue
            relative = path.relative_to(root).as_posix()
            if path.is_symlink():
                referenced = (child.name, relative) in lexical
                target = _canonical_relative(child.name, relative)
                if target and (child.name, target) in canonical:
                    referenced = True
            else:
                referenced = (child.name, relative) in canonical
            # A sidecar is not named by the job. It stays while its upload does.
            owner = _sidecar_owner(relative)
            if owner and (
                (child.name, owner) in lexical or (child.name, owner) in canonical
            ):
                referenced = True
            if referenced or not _is_older_than(path, moment, hours):
                continue
            if dry_run:
                doomed.append(relative)
                continue
            if _remove_file(path, root):
                doomed.append(relative)
    if not dry_run:
        _restore_directory_times(recorded)
    return doomed


def _session_has_active_row(session_id: str) -> bool:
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


def _session_has_row(session_id: str) -> bool:
    conn = db.get_connection()
    try:
        row = conn.execute(
            "SELECT 1 FROM jobs WHERE session_id = ? LIMIT 1",
            (session_id,),
        ).fetchone()
    finally:
        conn.close()
    return row is not None


def _has_young_file(root: Path, now: datetime, hours: int) -> bool:
    """True when any file, or a symlink, is younger than the TTL. Directories do not count."""
    try:
        paths = list(root.rglob("*"))
    except OSError:
        logger.exception("Could not list %s.", root)
        return True
    for path in paths:
        if path.is_symlink() or path.is_file():
            if not _is_older_than(path, now, hours):
                return True
    return False


def _expire_jobs_would_delete(job: dict, now: datetime) -> bool:
    """True when expire_jobs would drop this row. A running job never qualifies.

    A job whose render is still running does not qualify, and neither does a
    parent whose matrix that render still reads. The answer is the dry run of
    expire_jobs, so this check cannot drift from the real delete.
    """
    if not sessions.is_hex_id(job.get("id") or "") or not sessions.is_hex_id(job.get("session_id") or ""):
        return False
    return job["id"] in set(expire_jobs(now, dry_run=True))


def _session_jobs(session_id: str) -> list[dict]:
    return [job for job in _load_jobs() if job.get("session_id") == session_id]


def _dry_run_rows_keep_session(session_id: str, now: datetime) -> bool:
    """A row this run would leave behind keeps the session.

    An expired row does not, unless expire_jobs would keep it. A running job
    past its expiry is not expired, so it still keeps the session.
    """
    for job in _session_jobs(session_id):
        if not _expire_jobs_would_delete(job, now):
            return True
    return False


def _dry_run_would_delete_file(
    session_id: str,
    relative: str,
    path: Path,
    now: datetime,
    hours: int,
    lexical: set[tuple[str, str]],
    canonical: set[tuple[str, str]],
    expired_ids: set[str],
    expired_uploads: set[str],
) -> bool:
    """True when this run would delete the file, so it does not keep the session."""
    for job_id in expired_ids:
        prefix = f"results/{job_id}/"
        if relative == f"results/{job_id}" or relative.startswith(prefix):
            return True
    if not relative.startswith("uploads/"):
        return False
    referenced = (session_id, relative) in canonical
    if path.is_symlink():
        if (session_id, relative) in lexical:
            referenced = True
        target = _canonical_relative(session_id, relative)
        if target and (session_id, target) in canonical:
            referenced = True
    if referenced:
        return False
    if relative in expired_uploads:
        return True
    return _is_older_than(path, now, hours)


def _dry_run_young_file_would_stay(root: Path, session_id: str, now: datetime, hours: int) -> bool:
    """True when a file this run would leave is younger than the TTL."""
    lexical, canonical = _upload_refs(now)
    expired_ids = {
        job["id"] for job in _session_jobs(session_id) if _expire_jobs_would_delete(job, now)
    }
    expired_uploads: set[str] = set()
    for job in _session_jobs(session_id):
        if job["id"] not in expired_ids:
            continue
        for relative in _input_paths(job):
            if relative.startswith("uploads/"):
                expired_uploads.add(relative)
    try:
        paths = list(root.rglob("*"))
    except OSError:
        logger.exception("Could not list %s.", root)
        return True
    for path in paths:
        if not path.is_symlink() and not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        if _dry_run_would_delete_file(
            session_id,
            relative,
            path,
            now,
            hours,
            lexical,
            canonical,
            expired_ids,
            expired_uploads,
        ):
            continue
        if not _is_older_than(path, now, hours):
            return True
    return False


def remove_empty_sessions(now=None, dry_run: bool = False) -> list[str]:
    """Delete a session folder with no job row and no file younger than the TTL.

    Empty subfolders do not count, and a directory's own time does not count.
    A symlink session is left alone. A queued or running row that appears
    before the folder is removed keeps it. The window after that check is
    accepted. dry_run lists a session whose only rows this run would delete,
    when every file it would leave is older than the TTL. It deletes nothing.
    """
    moment = _as_utc(now)
    hours = config.ORPHAN_UPLOAD_TTL_HOURS
    removed: list[str] = []
    root_dir = config.SESSIONS_DIR
    if not root_dir.is_dir():
        return removed
    for child in list(root_dir.iterdir()):
        if not sessions.is_hex_id(child.name) or child.is_symlink() or not child.is_dir():
            continue
        root = _session_root(child.name)
        if root is None or not root.is_dir():
            continue
        if dry_run:
            if _dry_run_rows_keep_session(child.name, moment):
                continue
            if _dry_run_young_file_would_stay(root, child.name, moment, hours):
                continue
            removed.append(child.name)
            continue
        if _session_has_row(child.name) or _has_young_file(root, moment, hours):
            continue
        if _session_has_active_row(child.name):
            continue
        try:
            shutil.rmtree(root)
        except OSError:
            logger.exception("Could not delete session %s.", child.name)
            continue
        removed.append(child.name)
    return removed


def _expired_upload_paths(now: datetime) -> list[str]:
    """Uploads an expired job names, except one a remaining job still resolves to.

    A path folded with `..` does not count unless it resolves to that file.
    """
    _lexical, canonical = _upload_refs(now)
    found: list[str] = []
    seen: set[tuple[str, str]] = set()
    for job in _load_jobs():
        session_id = job.get("session_id") or ""
        if not sessions.is_hex_id(job.get("id") or "") or not sessions.is_hex_id(session_id):
            continue
        if jobs.effective_status(job, now=now) != jobs.STATUS_EXPIRED:
            continue
        for relative in _input_paths(job):
            if not relative.startswith("uploads/"):
                continue
            key = (session_id, relative)
            if key in seen or key in canonical:
                continue
            seen.add(key)
            found.append(relative)
    return found


def _old_tombstone_hashes(cutoff: datetime) -> list[str]:
    """Hashes whose deleted_at is strictly before cutoff. Nothing is deleted."""
    conn = db.get_connection()
    try:
        rows = conn.execute("SELECT token_hash, deleted_at FROM tombstones").fetchall()
    finally:
        conn.close()
    found = []
    for row in rows:
        try:
            deleted = jobs._parse_utc(row["deleted_at"])
        except (TypeError, ValueError):
            continue
        if deleted < cutoff:
            found.append(row["token_hash"])
    return found


def _preview_root() -> Path:
    return Path(config.DATA_DIR) / "sample-previews"


def _folder_mtime(path: Path) -> datetime | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    except OSError:
        return None


def drop_preview_revisions(preview_id: str, analysis: str, revisions: list[int]) -> None:
    """Delete only the named revision folders of one preview pair."""
    root = _preview_root() / preview_id / analysis
    for revision in revisions:
        folder = root / str(int(revision))
        if folder.is_dir() and not folder.is_symlink():
            try:
                shutil.rmtree(folder)
            except OSError:
                logger.exception("Could not delete preview folder %s.", folder)
    try:
        root.rmdir()
    except OSError:
        pass
    try:
        (_preview_root() / preview_id).rmdir()
    except OSError:
        pass


def sweep_example_previews(now=None, dry_run: bool = False) -> list[str]:
    """Delete expired preview rows and folders. dry_run deletes nothing.

    Each (preview_id, analysis) pair expires on its own. A running preview
    is kept. An orphan folder with no row is deleted when it is older than
    the TTL. The visitor folder is removed once it is empty.
    """
    moment = _as_utc(now)
    cutoff = moment - timedelta(hours=config.SAMPLE_PREVIEW_TTL_HOURS)
    removed: list[str] = []
    conn = db.get_connection()
    try:
        pairs = conn.execute(
            "SELECT DISTINCT preview_id, example_key FROM renders "
            "WHERE job_id IS NULL AND preview_id IS NOT NULL AND example_key IS NOT NULL"
        ).fetchall()
        live_pairs = set()
        for row in pairs:
            preview_id = row["preview_id"]
            analysis = row["example_key"]
            live_pairs.add((preview_id, analysis))
            running = conn.execute(
                "SELECT 1 FROM renders WHERE job_id IS NULL AND preview_id = ? "
                "AND example_key = ? AND status = 'running'",
                (preview_id, analysis),
            ).fetchone()
            if running is not None:
                continue
            newest = conn.execute(
                "SELECT MAX(created_at) FROM renders WHERE job_id IS NULL "
                "AND preview_id = ? AND example_key = ?",
                (preview_id, analysis),
            ).fetchone()[0]
            try:
                created = datetime.fromisoformat(newest)
            except (TypeError, ValueError):
                created = cutoff - timedelta(seconds=1)
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            if created >= cutoff:
                continue
            relative = f"{preview_id}/{analysis}"
            removed.append(relative)
            if dry_run:
                continue
            conn.execute(
                "DELETE FROM renders WHERE job_id IS NULL AND preview_id = ? "
                "AND example_key = ?",
                (preview_id, analysis),
            )
            conn.commit()
            folder = _preview_root() / preview_id / analysis
            if folder.is_dir() and not folder.is_symlink():
                try:
                    shutil.rmtree(folder)
                except OSError:
                    logger.exception("Could not delete preview folder %s.", folder)
            parent = _preview_root() / preview_id
            try:
                parent.rmdir()
            except OSError:
                pass
    finally:
        conn.close()

    root = _preview_root()
    if not root.is_dir() or root.is_symlink():
        return removed
    try:
        visitors = list(root.iterdir())
    except OSError:
        logger.exception("Could not list %s.", root)
        return removed
    for visitor in visitors:
        if visitor.is_symlink() or not visitor.is_dir():
            continue
        try:
            analyses = list(visitor.iterdir())
        except OSError:
            logger.exception("Could not list %s.", visitor)
            continue
        for folder in analyses:
            if folder.is_symlink() or not folder.is_dir():
                continue
            if (visitor.name, folder.name) in live_pairs:
                continue
            stamped = _folder_mtime(folder)
            if stamped is None or stamped >= cutoff:
                continue
            relative = f"{visitor.name}/{folder.name}"
            if relative not in removed:
                removed.append(relative)
            if dry_run:
                continue
            try:
                shutil.rmtree(folder)
            except OSError:
                logger.exception("Could not delete orphan preview folder %s.", folder)
        if dry_run:
            continue
        try:
            visitor.rmdir()
        except OSError:
            pass
    return removed


def run_cleanup(now=None, dry_run: bool = False):
    """Delete expired jobs, unused uploads, empty sessions, old tombstones, and expired previews.

    A failed step does not stop the next. dry_run reports what a real run
    would delete and deletes nothing. A real run returns the expired job ids.
    Rows for a folder that is already missing are deleted only on a real run.
    """
    moment = _as_utc(now)
    deleted: list[str] = []
    expired_uploads = _expired_upload_paths(moment) if dry_run else []
    try:
        deleted = expire_jobs(now, dry_run=dry_run)
    except Exception:
        logger.exception("Could not delete expired jobs.")
    swept: list[str] = []
    try:
        swept = sweep_orphan_uploads(now, dry_run=dry_run)
    except Exception:
        logger.exception("Could not delete unused uploads.")
    emptied: list[str] = []
    try:
        emptied = remove_empty_sessions(now, dry_run=dry_run)
    except Exception:
        logger.exception("Could not delete empty sessions.")
    tombstones: list[str] = []
    try:
        cutoff = moment - timedelta(days=config.TOMBSTONE_DAYS)
        tombstones = _old_tombstone_hashes(cutoff)
        if not dry_run and tombstones:
            jobs.purge_tombstones(cutoff)
    except Exception:
        logger.exception("Could not forget old tombstones.")
    if not dry_run:
        try:
            delete_orphan_job_rows()
        except Exception:
            logger.exception("Could not delete rows for a missing session folder.")
    previews: list[str] = []
    try:
        previews = sweep_example_previews(now, dry_run=dry_run)
    except Exception:
        logger.exception("Could not delete expired example previews.")
    if not dry_run:
        return deleted
    uploads: list[str] = []
    seen_uploads: set[str] = set()
    for relative in expired_uploads + swept:
        if relative in seen_uploads:
            continue
        seen_uploads.add(relative)
        uploads.append(relative)
    return {
        "jobs": deleted,
        "uploads": uploads,
        "sessions": emptied,
        "tombstones": tombstones,
        "previews": previews,
    }
