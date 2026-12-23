"""CRUD for the jobs table. The queue is FIFO.

Each job stores a 43-character url-safe token, an expiry, an optional parent
job id, and an error code. Stored statuses are queued, running, finished,
failed, timeout, interrupted, and resource_limit. effective_status returns
expired for queued and every terminal status, including finished, once the
expiry has passed. A running job does not expire. expired is never stored.
A tombstone keeps the hash of a deleted token, not the token.

interrupt_jobs_left_running marks every running job interrupted when the
single worker starts after a restart. Queued jobs stay queued.
claim_next_job skips a queued job whose expiry has passed and leaves that
row queued.

result_view.build_result is the only public view of a job. Callers inside
the app still receive the full row. create_child_job inserts a map or a
shift linked to a preprocess, average, or difference job. The lookup of an
existing child and the insert are one transaction. The analyze page does
not reuse an earlier matrix; a new analysis uploads its CSVs, or a map or
shift reads the parent CSV through from_token.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from . import config
from . import db as db_module

STATUS_QUEUED = "queued"
STATUS_RUNNING = "running"
STATUS_FINISHED = "finished"
STATUS_FAILED = "failed"
STATUS_TIMEOUT = "timeout"
STATUS_INTERRUPTED = "interrupted"
STATUS_RESOURCE_LIMIT = "resource_limit"
STATUS_EXPIRED = "expired"

# Every status except queued and running. finished is terminal, but a
# finished job is written by mark_finished, not mark_ended.
TERMINAL_STATUSES = {
    STATUS_FINISHED,
    STATUS_FAILED,
    STATUS_TIMEOUT,
    STATUS_INTERRUPTED,
    STATUS_RESOURCE_LIMIT,
}
ENDED_STATUSES = TERMINAL_STATUSES - {STATUS_FINISHED}

_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")


def new_token() -> str:
    """43 url-safe characters, 256 bits. The spec asks for at least 128."""
    return secrets.token_urlsafe(32)


def is_token(value) -> bool:
    """True only for a 43-character url-safe token. A job id does not match.

    fullmatch rejects a trailing newline. $ would accept one.
    """
    if not isinstance(value, str):
        return False
    return re.fullmatch(_TOKEN_PATTERN, value) is not None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def format_utc_timestamp(value: str | None) -> str | None:
    """UTC with milliseconds and a Z suffix, so browsers can parse it.

    The job status API and the result page both use this. A value stored
    with microseconds and a numeric offset is rewritten to the same shape.
    """
    if not value:
        return value
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    else:
        parsed = parsed.astimezone(timezone.utc)
    return parsed.strftime("%Y-%m-%dT%H:%M:%S.") + f"{parsed.microsecond // 1000:03d}Z"


def create_job(
    session_id: str,
    function: str,
    params: dict,
    *,
    parent_job_id: str | None = None,
    expires_at: str | None = None,
    is_sample: bool = False,
) -> str:
    """Create a queued job and return its 32-hex id.

    expires_at, when given, is an ISO 8601 string and is stored as given.
    A child copies its parent's stored value that way. When omitted, expiry
    is the same moment as created_at plus SESSION_RETENTION_DAYS.
    """
    job_id = uuid.uuid4().hex
    created = datetime.now(timezone.utc)
    if expires_at is None:
        expires_at = (created + timedelta(days=config.SESSION_RETENTION_DAYS)).isoformat()
    conn = db_module.get_connection()
    try:
        conn.execute(
            "INSERT INTO jobs ("
            "id, session_id, function, params_json, status, created_at, "
            "token, expires_at, parent_job_id, is_sample"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                job_id,
                session_id,
                function,
                json.dumps(params),
                STATUS_QUEUED,
                created.isoformat(),
                new_token(),
                expires_at,
                parent_job_id,
                1 if is_sample else 0,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return job_id


def create_child_job(
    session_id: str,
    function: str,
    params: dict,
    *,
    parent_job_id: str,
    expires_at: str | None,
    is_sample: bool = False,
) -> dict:
    """Insert a child, or return the live child of the same function.

    One immediate transaction covers the lookup and the insert, so two
    requests cannot both create a child. A child whose effective status is
    queued, running, or finished blocks another of that function. A failed,
    timeout, interrupted, or resource_limit child does not. expires_at is
    stored as given, which is the parent's stored value.
    """
    job_id = uuid.uuid4().hex
    token = new_token()
    created = datetime.now(timezone.utc)
    conn = db_module.get_connection()
    previous = conn.isolation_level
    conn.isolation_level = None
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE parent_job_id = ? AND function = ?",
                (parent_job_id, function),
            ).fetchall()
            for row in rows:
                child = _row_to_dict(row)
                if effective_status(child) in (
                    STATUS_QUEUED,
                    STATUS_RUNNING,
                    STATUS_FINISHED,
                ):
                    conn.execute("COMMIT")
                    return {"created": False, "token": child["token"]}
            conn.execute(
                "INSERT INTO jobs ("
                "id, session_id, function, params_json, status, created_at, "
                "token, expires_at, parent_job_id, is_sample"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    job_id,
                    session_id,
                    function,
                    json.dumps(params),
                    STATUS_QUEUED,
                    created.isoformat(),
                    token,
                    expires_at,
                    parent_job_id,
                    1 if is_sample else 0,
                ),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.isolation_level = previous
        conn.close()
    return {"created": True, "job_id": job_id, "token": token}


def count_queued(now=None) -> int:
    """Queued jobs that claim_next_job would still start.

    Expired queued rows are not counted. This read and the later insert
    are not one transaction, so concurrent submits can go a few past the cap.
    """
    conn = db_module.get_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE status = 'queued'"
        ).fetchall()
    finally:
        conn.close()
    return sum(
        effective_status(_row_to_dict(row), now=now) != STATUS_EXPIRED
        for row in rows
    )


def live_child(parent_job_id: str, function: str) -> dict | None:
    """A queued, running, or finished child of this function, or None.

    Read-only. create_child_job repeats the check inside its insert transaction.
    """
    for child in children_of(parent_job_id):
        if child.get("function") != function:
            continue
        if effective_status(child) in (STATUS_QUEUED, STATUS_RUNNING, STATUS_FINISHED):
            return child
    return None


def children_of(parent_job_id: str) -> list[dict]:
    """Rows whose parent is this job. An empty id does not query."""
    if not parent_job_id:
        return []
    conn = db_module.get_connection()
    try:
        rows = conn.execute(
            "SELECT * FROM jobs WHERE parent_job_id = ?",
            (parent_job_id,),
        ).fetchall()
    finally:
        conn.close()
    return [_row_to_dict(row) for row in rows]


def get_job(job_id: str) -> Optional[dict]:
    conn = db_module.get_connection()
    try:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return _row_to_dict(row)


def get_job_by_token(token) -> Optional[dict]:
    """Return the job for this token, or None.

    A value that is not a token does not touch the database. A row whose
    token is NULL is never matched.
    """
    if not is_token(token):
        return None
    conn = db_module.get_connection()
    try:
        row = conn.execute("SELECT * FROM jobs WHERE token = ?", (token,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return _row_to_dict(row)


def _parse_utc(value: str) -> datetime:
    """Parse an ISO timestamp. A naive value is UTC."""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def effective_status(job: dict, now=None) -> str:
    """Stored status, or expired once a job that is not running is past its expiry.

    queued and every terminal status, including finished, can expire. A
    running job never does. A missing expires_at stays as stored and does
    not raise. Both timestamps are parsed: text order is wrong when one
    value has no fractional seconds.
    """
    stored = job.get("status")
    expires_raw = job.get("expires_at")
    if stored == STATUS_RUNNING or not expires_raw:
        return stored
    if stored != STATUS_QUEUED and stored not in TERMINAL_STATUSES:
        return stored
    if now is None:
        moment = datetime.now(timezone.utc)
    elif isinstance(now, datetime):
        moment = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        moment = moment.astimezone(timezone.utc)
    else:
        moment = _parse_utc(now)
    if moment >= _parse_utc(expires_raw):
        return STATUS_EXPIRED
    return stored


def claim_next_job(now=None) -> Optional[dict]:
    """Atomically take the oldest queued job that has not expired and mark it running.

    Expiry is effective_status, so the boundary and a missing expires_at
    match the result page. The check is in Python: the stored ISO strings
    do not all share one text form. An expired queued row stays queued.
    now is a datetime or an ISO string for tests. None uses the clock.
    """
    conn = db_module.get_connection()
    try:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT * FROM jobs WHERE status = 'queued' ORDER BY created_at"
        ).fetchall()
        chosen = None
        for row in rows:
            if effective_status(_row_to_dict(row), now=now) == STATUS_EXPIRED:
                continue
            chosen = row
            break
        if chosen is None:
            conn.commit()
            return None
        updated = conn.execute(
            "UPDATE jobs SET status = 'running', started_at = ? "
            "WHERE id = ? AND status = 'queued'",
            (_now(), chosen["id"]),
        )
        conn.commit()
        if updated.rowcount != 1:
            return None
    finally:
        conn.close()
    return _row_to_dict(chosen)


def mark_finished(job_id: str, outputs: list[str], metadata: dict) -> None:
    conn = db_module.get_connection()
    try:
        conn.execute(
            "UPDATE jobs SET status = 'finished', outputs_json = ?, finished_at = ? WHERE id = ?",
            (json.dumps({"outputs": outputs, "metadata": metadata}), _now(), job_id),
        )
        conn.commit()
    finally:
        conn.close()


RESTART_MESSAGE = "The server restarted while this job was running. Please run it again."


def interrupt_jobs_left_running() -> list[dict]:
    """Mark every job still listed as running interrupted. Returns id and session_id.

    Queued rows are not touched. The worker calls this on start. It is safe
    only while one worker runs, because a second worker would interrupt a
    job the first one is still executing.
    """
    conn = db_module.get_connection()
    try:
        rows = conn.execute(
            "SELECT id, session_id FROM jobs WHERE status = 'running'"
        ).fetchall()
        if rows:
            conn.execute(
                "UPDATE jobs SET status = ?, error_message = ?, error_code = ?, finished_at = ? "
                "WHERE status = 'running'",
                (STATUS_INTERRUPTED, RESTART_MESSAGE, None, _now()),
            )
            conn.commit()
    finally:
        conn.close()
    return [{"id": row["id"], "session_id": row["session_id"]} for row in rows]


def mark_ended(job_id: str, status: str, message: str, error_code: str | None = None) -> None:
    """Record a terminal status other than finished.

    finished is written by mark_finished. queued, running, expired, and any
    other value outside ENDED_STATUSES raise ValueError.
    """
    if status not in ENDED_STATUSES:
        raise ValueError("status must be one of failed, timeout, interrupted, resource_limit")
    conn = db_module.get_connection()
    try:
        conn.execute(
            "UPDATE jobs SET status = ?, error_message = ?, error_code = ?, finished_at = ? "
            "WHERE id = ?",
            (status, message, error_code, _now(), job_id),
        )
        conn.commit()
    finally:
        conn.close()


def mark_failed(job_id: str, error_message: str) -> None:
    mark_ended(job_id, STATUS_FAILED, error_message)


def token_hash(token: str) -> str:
    """SHA-256 hex of the token text. A tombstone stores this, not the token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def add_tombstone(token: str, expired_at: str) -> None:
    """Record a deleted token. A second call leaves the first row unchanged."""
    conn = db_module.get_connection()
    try:
        conn.execute(
            "INSERT OR IGNORE INTO tombstones (token_hash, expired_at, deleted_at) "
            "VALUES (?, ?, ?)",
            (token_hash(token), expired_at, _now()),
        )
        conn.commit()
    finally:
        conn.close()


def is_tombstoned(token) -> bool:
    """True when this token's hash is stored. A bad token does not query."""
    if not is_token(token):
        return False
    conn = db_module.get_connection()
    try:
        row = conn.execute(
            "SELECT 1 FROM tombstones WHERE token_hash = ?",
            (token_hash(token),),
        ).fetchone()
    finally:
        conn.close()
    return row is not None


def purge_tombstones(older_than: datetime) -> int:
    """Delete tombstones whose deleted_at is strictly before older_than.

    A naive cutoff is UTC. Rows are compared as parsed timestamps, because
    stored text may omit microseconds.
    """
    if older_than.tzinfo is None:
        cutoff = older_than.replace(tzinfo=timezone.utc)
    else:
        cutoff = older_than.astimezone(timezone.utc)
    conn = db_module.get_connection()
    try:
        rows = conn.execute("SELECT token_hash, deleted_at FROM tombstones").fetchall()
        doomed = [
            row["token_hash"]
            for row in rows
            if _parse_utc(row["deleted_at"]) < cutoff
        ]
        for digest in doomed:
            conn.execute("DELETE FROM tombstones WHERE token_hash = ?", (digest,))
        conn.commit()
    finally:
        conn.close()
    return len(doomed)


def _file_label(path) -> str:
    """Original upload name, without the session's uuid prefix."""
    from .samples import entry_for, sample_id_of

    sample_id = sample_id_of(path)
    if sample_id is not None:
        entry = entry_for(sample_id)
        return entry["filename"] if entry is not None else sample_id
    if not isinstance(path, str):
        return ""
    name = Path(str(path)).name
    prefix, separator, rest = name.partition("_")
    if separator and len(prefix) == 32 and all(char in "0123456789abcdef" for char in prefix) and rest:
        return rest
    return name


def _result_job_id(path: str) -> str:
    """Job id when the path is results/<job_id>/..., otherwise empty."""
    text = str(path).replace("\\", "/")
    if not text.startswith("results/"):
        return ""
    job_id, separator, _tail = text[len("results/"):].partition("/")
    if not separator or not job_id:
        return ""
    return job_id


def _input_label(path: str, session_id: str, seen: set[str]) -> str:
    """Source of a result from this session, or the upload file name.

    A missing job, a job from another session, or a cycle keeps the file
    name. Another session's trajectory name is never shown.
    """
    job_id = _result_job_id(path)
    if job_id and job_id not in seen:
        job = get_job(job_id)
        if job is not None and job.get("session_id") == session_id:
            source = _job_source(job, seen | {job_id})
            if source:
                return source
    return _file_label(path)


def _join_names(names: list[str]) -> str:
    """Join input names. More than three keep the first two and a count."""
    if len(names) > 3:
        return f"{names[0]} + {names[1]} + {len(names) - 2} more"
    return " + ".join(names)


def _job_source(job: dict, seen: set[str] | None = None) -> str:
    """Trajectory name, or the sources of the matrices that were combined."""
    seen = set() if seen is None else seen
    params = job.get("params") or {}
    session_id = job.get("session_id") or ""
    if job["function"] == "preprocess":
        chosen = params.get("trajectory_path") or params.get("topology_path") or ""
        return _file_label(chosen)
    if job["function"] == "matrix_average":
        names = [
            _input_label(path, session_id, seen)
            for path in params.get("csv_paths") or []
            if path
        ]
        return _join_names(names)
    if job["function"] == "matrix_subtract":
        left = _input_label(params.get("csv_path_a") or "", session_id, seen)
        right = _input_label(params.get("csv_path_b") or "", session_id, seen)
        if left or right:
            return f"{left} - {right}".strip()
    return ""


def _row_to_dict(row) -> dict:
    result = dict(row)
    result["params"] = json.loads(result.pop("params_json") or "{}")
    outputs_raw = result.pop("outputs_json", None)
    result["outputs"] = json.loads(outputs_raw) if outputs_raw else None
    return result
