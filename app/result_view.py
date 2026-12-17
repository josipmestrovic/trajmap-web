"""What a token request may show or send.

build_result is the public job. It never includes a session id, a filesystem
path, or the stored metadata dict. A finished job may include n_residues
and n_frames when those stored values are ints. A child adds the parent
token, and a preprocess job adds the token of each live child. output_file
is the one finished file a download may send. It does not create directories.
"""

from __future__ import annotations

from pathlib import Path

from . import config, db, jobs, sessions
from .limits import _whole_minutes

_FAILURE_STATUSES = {
    jobs.STATUS_FAILED,
    jobs.STATUS_TIMEOUT,
    jobs.STATUS_INTERRUPTED,
    jobs.STATUS_RESOURCE_LIMIT,
}


def _source_label(job: dict) -> str:
    """A file name, never a path. Combined jobs use the names already joined."""
    named = jobs._job_source(job)
    if named:
        return named
    params = job.get("params") or {}
    parent_id = params.get("csv_from_job")
    if isinstance(parent_id, str) and parent_id:
        parent = jobs.get_job(parent_id)
        if parent is not None and parent.get("function") == "preprocess":
            return jobs._job_source(parent)
    # csv_path is the matrix for a shift job. shift_csv_path is the input a
    # stored shift2graph row kept. The first name that is set is shown.
    for key in ("csv_path", "shift_csv_path", "trajectory_path", "topology_path"):
        value = params.get(key)
        if isinstance(value, str) and value:
            return jobs._file_label(value)
    return ""


def _jobs_ahead(job: dict) -> int | None:
    """How many earlier queued jobs are still in the table.

    The count compares created_at as text, the same ORDER BY claim_next_job
    uses. A tie on created_at is not counted as ahead. A queued job whose
    expiry has passed is included. claim_next_job skips that job, so the
    count can be higher than the number of jobs the worker will start.
    """
    if job.get("status") != jobs.STATUS_QUEUED:
        return None
    conn = db.get_connection()
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE status = 'queued' AND created_at < ?",
            (job["created_at"],),
        ).fetchone()
    finally:
        conn.close()
    return int(row[0])


def _max_runtime_minutes(function: str) -> int:
    """The limit the worker applies, in whole minutes, read at call time.

    Preprocess uses the longer timeout. Everything else uses the job timeout.
    This matches worker.timeout_for without importing the worker.
    """
    seconds = (
        config.PREPROCESS_TIMEOUT_SECONDS
        if function == "preprocess"
        else config.JOB_TIMEOUT_SECONDS
    )
    return _whole_minutes(seconds)


def _output_files(job: dict) -> list[dict]:
    """Files that exist in the results folder. Names only, no paths."""
    stored = job.get("outputs") or {}
    names = stored.get("outputs") or []
    folder = sessions.existing_job_results_dir(job.get("session_id") or "", job["id"])
    if folder is None:
        return []
    items = []
    for name in names:
        if not isinstance(name, str) or not name or name != name.strip():
            continue
        if "/" in name or "\\" in name or name in (".", ".."):
            continue
        path = folder / name
        if not path.is_file():
            continue
        if path.resolve().parent != folder.resolve():
            continue
        items.append({"id": name, "label": name, "size_bytes": path.stat().st_size})
    return items


def output_file(token: str, name: str) -> tuple[Path, str] | None:
    """The results folder and file name for one finished job, or None.

    The checks follow build_result: a real token, no tombstone, a live row,
    and effective status finished. The name must be one file _output_files
    already accepted. This does not create directories.
    """
    if not jobs.is_token(token):
        return None
    if jobs.is_tombstoned(token):
        return None
    job = jobs.get_job_by_token(token)
    if job is None:
        return None
    if jobs.effective_status(job) != jobs.STATUS_FINISHED:
        return None
    for item in _output_files(job):
        if item["id"] == name:
            folder = sessions.existing_job_results_dir(job["session_id"], job["id"])
            if folder is None:
                return None
            return folder, name
    return None


def _public_metadata(job: dict) -> dict:
    """Residue and frame counts only, and only when each is a real int.

    A bool is an int in Python, so it is rejected by type. Anything else
    stored in metadata, including molecule, stays on the row.
    """
    stored = job.get("outputs") or {}
    raw = stored.get("metadata") if isinstance(stored, dict) else None
    if not isinstance(raw, dict):
        return {}
    kept = {}
    for key in ("n_residues", "n_frames"):
        value = raw.get(key)
        if type(value) is int:
            kept[key] = value
    return kept


def _expired() -> dict:
    return {"status": jobs.STATUS_EXPIRED, "outputs": []}


def _parent_token(job: dict) -> str:
    """The parent preprocess token, or empty. Never an id."""
    parent_id = job.get("parent_job_id")
    if not isinstance(parent_id, str) or not parent_id:
        return ""
    parent = jobs.get_job(parent_id)
    if parent is None:
        return ""
    token = parent.get("token")
    if not isinstance(token, str) or not jobs.is_token(token):
        return ""
    return token


def _continuations(job: dict) -> dict[str, str]:
    """Live children of a preprocess job, one token per function."""
    if job.get("function") != "preprocess":
        return {}
    found = {}
    for child in jobs.children_of(job["id"]):
        if jobs.effective_status(child) not in (
            jobs.STATUS_QUEUED,
            jobs.STATUS_RUNNING,
            jobs.STATUS_FINISHED,
        ):
            continue
        token = child.get("token")
        if isinstance(token, str) and jobs.is_token(token):
            found[child["function"]] = token
    return found


def build_result(token) -> dict | None:
    """Public fields for this token, or None when the token is unknown.

    A tombstone is checked before the job row, so a deleted token stays
    expired even if the row is still there. An expired job is the same
    small object: status and an empty outputs list, and nothing else.
    """
    if not jobs.is_token(token):
        return None
    if jobs.is_tombstoned(token):
        return _expired()
    job = jobs.get_job_by_token(token)
    if job is None:
        return None
    status = jobs.effective_status(job)
    if status == jobs.STATUS_EXPIRED:
        return _expired()
    body = {
        "status": status,
        "function": job["function"],
        "submitted_at": jobs.format_utc_timestamp(job.get("created_at")),
        "started_at": jobs.format_utc_timestamp(job.get("started_at")),
        "finished_at": jobs.format_utc_timestamp(job.get("finished_at")),
        "expires_at": jobs.format_utc_timestamp(job.get("expires_at")),
        "jobs_ahead": _jobs_ahead(job),
        "max_runtime_minutes": _max_runtime_minutes(job["function"]),
        "params": {"source": _source_label(job)},
    }
    if status == jobs.STATUS_FINISHED:
        body["outputs"] = _output_files(job)
        metadata = _public_metadata(job)
        if metadata:
            body["metadata"] = metadata
    parent_token = _parent_token(job)
    if parent_token:
        body["parent_token"] = parent_token
    continuations = _continuations(job)
    if continuations:
        body["continuations"] = continuations
    if status in _FAILURE_STATUSES:
        body["error_message"] = job.get("error_message")
        body["error_code"] = job.get("error_code")
        body["reference_id"] = job["id"]
    return body
