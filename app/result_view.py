"""What a token request may show or send.

build_result is the public job. It never includes a session id, a filesystem
path, or the stored metadata dict. A finished job may include n_residues
and n_frames when those stored values are ints. A child adds the parent
token, and a preprocess job adds the token of each live child. output_file
is the one finished file a download may send. It does not create directories.
latest_render_body is the public render status: the newest request and the
last good render, with file ids and no paths.
"""

from __future__ import annotations

from pathlib import Path

from . import config, db, jobs, renders, sessions
from .validation import map_color_limits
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
        if value:
            label = jobs._file_label(value)
            if label:
                return label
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


def render_outputs(job: dict, revision: int, names: list) -> list[dict]:
    """Files of one render revision. Names only, no paths.

    The id is render/<revision>/<name>, which is the download path after
    the token. A missing file is left out.
    """
    folder = sessions.existing_job_results_dir(job.get("session_id") or "", job["id"])
    if folder is None:
        return []
    render_dir = folder / "render" / str(int(revision))
    items = []
    for name in names:
        if not isinstance(name, str) or not name or name != name.strip():
            continue
        if "/" in name or "\\" in name or name in (".", ".."):
            continue
        path = render_dir / name
        if not path.is_file():
            continue
        if path.resolve().parent != render_dir.resolve():
            continue
        items.append({
            "id": f"render/{int(revision)}/{name}",
            "label": name,
            "size_bytes": path.stat().st_size,
        })
    return items


def preview_revision_outputs(analysis: str, preview_id: str, revision: int, names: list) -> list[dict]:
    """Files of one preview revision. Names and sizes only, no paths."""
    from .core.dispatcher import preview_revision_dir

    folder = preview_revision_dir(preview_id, analysis, revision)
    if not folder.is_dir():
        return []
    items = []
    for name in names:
        if not isinstance(name, str) or not name or name != name.strip():
            continue
        if "/" in name or "\\" in name or name in (".", ".."):
            continue
        path = folder / name
        if not path.is_file() or path.resolve().parent != folder.resolve():
            continue
        size = path.stat().st_size
        items.append({
            "name": name,
            "size": size,
            "label": name,
            "size_bytes": size,
        })
    return items


def _preview_output_names(analysis: str) -> list[str]:
    if analysis == "shift":
        return ["shift.csv", "graph.png"]
    return ["map.png"]


def latest_preview_body(analysis: str, preview_id: str) -> dict:
    """Latest preview request and last good preview for one visitor."""
    latest = renders.latest_preview(analysis, preview_id)
    latest_body = None
    if latest is not None:
        latest_body = {
            "revision": latest["revision"],
            "status": latest["status"],
            "params": latest.get("params") or {},
            "error_message": latest.get("error_message"),
        }
    stored = renders.last_good_preview(analysis, preview_id)
    last_good = None
    if isinstance(stored, dict) and isinstance(stored.get("revision"), int):
        last_good = {
            "revision": stored["revision"],
            "params": stored.get("params") or {},
            "outputs": preview_revision_outputs(
                analysis,
                preview_id,
                stored["revision"],
                _preview_output_names(analysis),
            ),
        }
    return {"latest": latest_body, "last_good": last_good}


def preview_output_file(analysis: str, preview_id: str, revision: str, name: str):
    """The current preview folder and file name, or None. Creates nothing."""
    from .core.dispatcher import preview_revision_dir

    stored = renders.last_good_preview(analysis, preview_id)
    if not isinstance(stored, dict) or not isinstance(revision, str) or not revision.isdigit():
        return None
    wanted = int(revision)
    if stored.get("revision") != wanted:
        return None
    if name not in _preview_output_names(analysis):
        return None
    folder = preview_revision_dir(preview_id, analysis, wanted)
    path = folder / name
    if not path.is_file() or path.resolve().parent != folder.resolve():
        return None
    return folder, name


def latest_render_body(job: dict) -> dict:
    """Public latest render and last good render for one finished job."""
    latest = renders.latest_render(job["id"])
    latest_body = None
    if latest is not None:
        latest_body = {
            "revision": latest["revision"],
            "status": latest["status"],
            "params": latest.get("params") or {},
            "error_message": latest.get("error_message"),
        }
    stored = renders.last_good_render(job["id"])
    last_good = None
    if isinstance(stored, dict) and isinstance(stored.get("revision"), int):
        last_good = {
            "revision": stored["revision"],
            "params": stored.get("params") or {},
            "outputs": render_outputs(job, stored["revision"], stored.get("outputs") or []),
        }
    return {"latest": latest_body, "last_good": last_good}


def _shown_params(job: dict) -> dict:
    """Job params overlaid by the render the page should show.

    A queued or running request wins, so a reload keeps the values being
    drawn. Otherwise the last good render wins. A null clears that field.
    """
    from .core.dispatcher import _merged_render_params

    shown = dict(job.get("params") or {})
    latest = renders.latest_render(job["id"])
    overlay = None
    if latest is not None and latest.get("status") in (
        renders.STATUS_QUEUED,
        renders.STATUS_RUNNING,
    ):
        overlay = latest.get("params") or {}
    else:
        stored = renders.last_good_render(job["id"])
        if isinstance(stored, dict):
            overlay = stored.get("params") or {}
    if overlay is not None:
        shown = _merged_render_params(shown, overlay)
    return shown


def _field(params: dict, key: str, default=""):
    value = params.get(key, default)
    return "" if value is None else value


def example_edit_panel(analysis: str, preview_id: str | None) -> dict | None:
    """Prefill for an example edit panel, or None when that example has no panel."""
    from .core.dispatcher import EXAMPLE_RECIPES, _merged_render_params

    if analysis not in ("map", "shift", "average"):
        return None
    function = "shift" if analysis == "shift" else "matrix2map"
    params = dict(EXAMPLE_RECIPES[analysis]["parameters"])
    latest = None
    stored = None
    if preview_id:
        latest = renders.latest_preview(analysis, preview_id)
        stored = renders.last_good_preview(analysis, preview_id)
    overlay = None
    if latest is not None and latest.get("status") in (
        renders.STATUS_QUEUED,
        renders.STATUS_RUNNING,
    ):
        overlay = latest.get("params") or {}
    elif isinstance(stored, dict):
        overlay = stored.get("params") or {}
    if overlay is not None:
        params = _merged_render_params(params, overlay)
    panel = {
        "function": function,
        "latest_status": None if latest is None else latest.get("status"),
        "latest_revision": None if latest is None else latest.get("revision"),
        "last_good_revision": None if not isinstance(stored, dict) else stored.get("revision"),
        "render_files": [],
        "render_url": f"/api/examples/{analysis}/renders",
        "latest_url": f"/api/examples/{analysis}/renders/latest",
        "file_url": f"/api/examples/{analysis}/renders",
    }
    if isinstance(stored, dict) and isinstance(stored.get("revision"), int) and preview_id:
        panel["render_files"] = preview_revision_outputs(
            analysis, preview_id, stored["revision"], _preview_output_names(analysis)
        )
    if function == "matrix2map":
        try:
            cmap = int(params.get("cmap", 0))
        except (TypeError, ValueError):
            cmap = 0
        vmin, vmax = map_color_limits(params, cmap)
        panel["values"] = {
            "title": _field(params, "title"),
            "vmin": vmin,
            "vmax": vmax,
            "cmap": cmap,
            "aspect": _field(params, "aspect", 0),
            "x_major": _field(params, "x_major"),
            "x_minor": _field(params, "x_minor"),
            "y_major": _field(params, "y_major"),
            "y_minor": _field(params, "y_minor"),
        }
    else:
        roll = params.get("roll_avg", 0)
        panel["values"] = {
            "res1": _field(params, "res1", 1),
            "res2": _field(params, "res2", 1),
            "time1": _field(params, "time1", 2),
            "time2": _field(params, "time2", 2),
            "roll_avg": "" if roll in (None, 0, "0") else roll,
            "y_min": _field(params, "y_min"),
            "y_max": _field(params, "y_max"),
            "color": _field(params, "color", "black"),
            "title": _field(params, "title"),
            "label": _field(params, "label"),
        }
    return panel


def edit_panel(token: str) -> dict | None:
    """Prefill for the result-page edit panel, or None when there is no panel.

    The public job JSON does not include these values. A finished map or
    shift is the only page that shows the panel.
    """
    if not jobs.is_token(token) or jobs.is_tombstoned(token):
        return None
    job = jobs.get_job_by_token(token)
    if job is None or jobs.effective_status(job) != jobs.STATUS_FINISHED:
        return None
    function = job.get("function")
    if function not in ("matrix2map", "shift"):
        return None
    params = _shown_params(job)
    latest = renders.latest_render(job["id"])
    stored = renders.last_good_render(job["id"])
    panel = {
        "function": function,
        "latest_status": None if latest is None else latest.get("status"),
        "latest_revision": None if latest is None else latest.get("revision"),
        "last_good_revision": None if not isinstance(stored, dict) else stored.get("revision"),
        "render_files": [],
        "render_url": f"/api/jobs/{token}/renders",
        "latest_url": f"/api/jobs/{token}/renders/latest",
        "file_url": f"/api/results/{token}/render",
    }
    if isinstance(stored, dict) and isinstance(stored.get("revision"), int):
        panel["render_files"] = render_outputs(
            job, stored["revision"], stored.get("outputs") or []
        )
    if function == "matrix2map":
        try:
            cmap = int(params.get("cmap", 0))
        except (TypeError, ValueError):
            cmap = 0
        vmin, vmax = map_color_limits(params, cmap)
        panel["values"] = {
            "title": _field(params, "title"),
            "vmin": vmin,
            "vmax": vmax,
            "cmap": cmap,
            "aspect": _field(params, "aspect", 0),
            "x_major": _field(params, "x_major"),
            "x_minor": _field(params, "x_minor"),
            "y_major": _field(params, "y_major"),
            "y_minor": _field(params, "y_minor"),
        }
    else:
        roll = params.get("roll_avg", 0)
        panel["values"] = {
            "res1": _field(params, "res1", 1),
            "res2": _field(params, "res2", 1),
            "time1": _field(params, "time1", 2),
            "time2": _field(params, "time2", 2),
            "roll_avg": "" if roll in (None, 0, "0") else roll,
            "y_min": _field(params, "y_min"),
            "y_max": _field(params, "y_max"),
            "color": _field(params, "color", "black"),
            "title": _field(params, "title"),
            "label": _field(params, "label"),
        }
    return panel


def render_output_file(token: str, revision: str, name: str) -> tuple[Path, str] | None:
    """The current render folder and file name, or None.

    Only the revision stored in render_json can be downloaded. An older
    revision, a name that is not one of its files, and a bad revision are
    all a miss. This does not create directories.
    """
    if not jobs.is_token(token):
        return None
    if jobs.is_tombstoned(token):
        return None
    job = jobs.get_job_by_token(token)
    if job is None or jobs.effective_status(job) != jobs.STATUS_FINISHED:
        return None
    if not isinstance(revision, str) or not revision.isdigit():
        return None
    wanted = int(revision)
    stored = renders.last_good_render(job["id"])
    if not isinstance(stored, dict) or stored.get("revision") != wanted:
        return None
    for item in render_outputs(job, wanted, stored.get("outputs") or []):
        if item["label"] == name:
            folder = sessions.existing_job_results_dir(job["session_id"], job["id"])
            if folder is None:
                return None
            return folder / "render" / str(wanted), name
    return None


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
        "sample_data": bool(job.get("is_sample")),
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
    if status == jobs.STATUS_FINISHED and job.get("function") in ("matrix2map", "shift"):
        latest = renders.latest_render(job["id"])
        stored = renders.last_good_render(job["id"])
        body["render"] = {
            "latest_status": None if latest is None else latest.get("status"),
            "latest_revision": None if latest is None else latest.get("revision"),
            "last_good_revision": None if not isinstance(stored, dict) else stored.get("revision"),
        }
    return body
