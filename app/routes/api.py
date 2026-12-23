"""JSON API used by the frontend: limits, upload, job create/status, sample
data, and result download. started_at uses
jobs.format_utc_timestamp, the same UTC form as the result page.

GET /api/jobs/<id> returns result_view.build_result for a token and the
same JSON 404 for anything else, including a 32-hex id. That response sets
no cookie and sends the privacy headers.

POST /api/jobs accepts from_token for matrix2map and shift. The child reads
the parent's CSV and expires with the parent. A miss on that parent is
the same 404 as an unknown job. A second live child of the same function
is 409 after those checks and before storage, the queue, and the rate,
so a duplicate records no rate event. A lost race can record one and
still answer 409. A client-supplied csv_from_job is 400. A parameter that
fails a known rule is 422: the body has the first message as error and
every message under fields. A path that leaves the session, or a file that
is missing, a directory, or a symlink, is the same 422. A path ending in
.meta.json is 422 and is not a job input. Too many distinct files, or too
large a total, is 422 on the file fields. The same resolved path counts
once. Low storage and a full queue are 503. Submitting too quickly is 429.
The queue count and the insert are not one transaction. No job row is stored
for a refusal.

GET /api/results/<token>/<name> sends one file of a finished job. Every
miss is the same JSON 404, including an expired job and the old files URL.
The response sets no cookie, sends the privacy headers, and sets
X-Content-Type-Options to nosniff. The type comes from the extension, not
from the operating system. A PNG requested with inline=1 is served inline.
Every other file, and a PNG without that query, is an attachment.

POST /api/jobs/<token>/renders queues one redraw of a finished map or shift.
Only the fields the result page edits are stored. Path keys, dpi, and any
other key are dropped. GET /api/jobs/<token>/renders/latest returns the
newest request and the last good render. Both are token requests.

POST /api/examples/<analysis>/renders queues one preview of a map, shift,
or average example. The preview belongs to the session cookie and does not
change the published example. Latest and the preview download need that
same cookie. A miss is 404 and does not count toward the lookup limit.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from flask import Blueprint, current_app, jsonify, request, send_from_directory

from .. import config, csv_info, jobs, renders, sessions
from .. import admission
from ..core.errors import TrajMapError
from ..limits import current_limits
from ..validation import (
    check_input_files,
    check_job_budget,
    dims_for,
    dims_from_parent,
    validate_params,
)
from ..result_view import (
    build_result,
    latest_preview_body,
    latest_render_body,
    output_file,
    preview_output_file,
    render_output_file,
)
from ..core.dispatcher import FUNCTION_NAMES
from ..sessions import get_or_create_session_id

api_bp = Blueprint("api", __name__)

_CHILD_FUNCTIONS = {"matrix2map", "shift"}

_RENDER_KEYS = {
    "matrix2map": (
        "title", "vmin", "vmax", "cmap", "aspect",
        "x_major", "x_minor", "y_major", "y_minor",
    ),
    "shift": (
        "res1", "res2", "time1", "time2", "roll_avg",
        "y_min", "y_max", "color", "title", "label",
    ),
}

_MATRIX_GONE = "The matrix for this job is no longer available."
_NOT_RENDERABLE = "This job does not support rendering."
_NOT_PREVIEWABLE = "This example does not support rendering."
_PREVIEW_MISSING = "Preview not found."
_PREVIEW_KEYS = {
    "map": "matrix2map",
    "shift": "shift",
    "average": "matrix2map",
}

_DOWNLOAD_TYPES = {
    ".png": "image/png",
    ".csv": "text/csv",
    ".pdb": "chemical/x-pdb",
}


@api_bp.route("/samples", methods=["GET"])
def list_samples():
    """Public sample catalog. No filesystem path is included."""
    from ..samples import public_manifest

    return jsonify({"files": public_manifest()})


@api_bp.route("/limits", methods=["GET"])
def limits():
    """Numbers for the limits panel.

    File size is enforced on upload. The average cap is enforced when a job
    is submitted and in the worker. TRAJMAP_MAX_TICKS is not in this response.
    """
    return jsonify(current_limits())


def file_too_large_message(nbytes: int) -> str:
    """Whole MiB, rounded up, for the 413 body."""
    mib = max(1, (int(nbytes) + 1024 * 1024 - 1) // (1024 * 1024))
    return f"File is {mib} MiB. The maximum file size is {config.MAX_FILE_MIB} MiB."


def _read_upload():
    """Read the uploaded file. Call this only after the admission checks.

    Accessing request.files makes Werkzeug read the body. A disconnect while
    that happens leaves no file under uploads/. The spooled temp file in
    TMPDIR is removed when the request closes.
    """
    from werkzeug.exceptions import ClientDisconnected, RequestEntityTooLarge

    try:
        return request.files.get("file"), None
    except RequestEntityTooLarge:
        raise
    except ClientDisconnected:
        return None, (jsonify({"error": "The upload was interrupted."}), 400)


@api_bp.route("/upload", methods=["POST"])
def upload():
    """Save one upload. Werkzeug spills it to a temp file after 500 KB.

    save() copies that file in 16 KB pieces, so the body is not held in RAM.
    The temp file lives in TMPDIR (otherwise /tmp) until the copy finishes,
    so the disk needs room for the temp copy and the saved file together.
    The request cap is one MiB above the file cap, for multipart overhead.
    A saved file over the file cap is still removed.
    """
    session_id = get_or_create_session_id()
    limit = config.MAX_FILE_MIB * 1024 * 1024
    declared = request.content_length
    if declared is not None and declared > config.content_length_bytes():
        return jsonify({"error": file_too_large_message(declared)}), 413
    # The body is copied to TMPDIR and then into the session, so the disk
    # needs about twice the declared size. Only one copy stays in the data
    # folder. A missing length uses the plain check.
    extra = 0 if declared is None else 2 * declared
    kept = 0 if declared is None else declared
    if admission.storage_is_low(extra, kept_bytes=kept):
        return jsonify({
            "error": "The server is temporarily out of storage. Please try again later.",
        }), 503
    limiter = current_app.extensions["trajmap_upload_limiter"]
    blocked, retry_after = limiter.check(
        request.remote_addr or "unknown",
        config.UPLOAD_RATE_MAX,
        config.UPLOAD_RATE_WINDOW_SECONDS,
    )
    if blocked:
        response = jsonify({
            "error": f"Too many uploads in a short time. Please wait {retry_after} s.",
        })
        response.status_code = 429
        response.headers["Retry-After"] = str(retry_after)
        return response
    if not admission.slots.try_acquire(session_id):
        return jsonify({
            "error": "Too many uploads at once. Please wait for one to finish.",
        }), 429
    limiter.record(
        request.remote_addr or "unknown",
        config.UPLOAD_RATE_WINDOW_SECONDS,
    )
    try:
        return _save_upload(session_id, limit)
    finally:
        admission.slots.release(session_id)


def _role_extension_error(filename: str, role: str) -> str | None:
    """Reject an extension the role does not accept.

    An empty role keeps the global set. The role is read only after the
    body has been parsed, because it travels in the multipart form.
    """
    suffix = Path(filename).suffix.lower()
    ext = suffix.lstrip(".")
    if not role:
        if ext in config.ALLOWED_UPLOAD_EXTENSIONS:
            return None
        return (
            f"Extension '.{ext}' is not allowed. Allowed: "
            f"{sorted(config.ALLOWED_UPLOAD_EXTENSIONS)}"
        )
    allowed = config.UPLOAD_ROLE_EXTENSIONS.get(role)
    if allowed is None:
        return "Unknown upload role."
    if ext in allowed:
        return None
    accepted = ", ".join(f".{item}" for item in allowed)
    shown = f'"{suffix}"' if suffix else '""'
    return f"{shown} is not supported for {role}. Accepted: {accepted}."


def _save_upload(session_id: str, limit: int):
    """Read and store the file. The caller holds the concurrency slot."""
    file, early = _read_upload()
    if early is not None:
        return early
    if file is None or file.filename == "":
        return jsonify({"error": "No file was attached."}), 400

    role = (request.form.get("role") or "").strip().lower()
    rejected = _role_extension_error(file.filename, role)
    if rejected is not None:
        return jsonify({"error": rejected}), 400

    safe_name = f"{uuid.uuid4().hex}_{Path(file.filename).name}"
    dest = sessions.session_dir(session_id) / "uploads" / safe_name
    try:
        file.save(dest)
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    size_bytes = dest.stat().st_size
    if size_bytes > limit:
        dest.unlink(missing_ok=True)
        return jsonify({"error": file_too_large_message(size_bytes)}), 413

    original = Path(file.filename).name
    meta = {"name": original, "size_bytes": size_bytes}
    ext = Path(file.filename).suffix.lstrip(".").lower()
    if ext == "csv":
        cap = config.CSV_INSPECT_MAX_MIB * 1024 * 1024
        if size_bytes > cap:
            # Too large to count here. The worker still checks the file later.
            meta["detected"] = None
        else:
            try:
                meta["detected"] = csv_info.detect(dest)
            except TrajMapError as exc:
                dest.unlink(missing_ok=True)
                return jsonify({"error": str(exc)}), 400
            except Exception:
                dest.unlink(missing_ok=True)
                raise
    try:
        csv_info.write_sidecar(dest, meta)
    except Exception:
        # The stored name and size live only in the sidecar, so drop the upload too.
        dest.unlink(missing_ok=True)
        dest.with_name(dest.name + ".meta.json").unlink(missing_ok=True)
        current_app.logger.exception("Could not write the upload sidecar.")
        return jsonify({"error": "The upload could not be saved."}), 500

    body = {
        "path": f"uploads/{safe_name}",
        "name": original,
        "size_bytes": size_bytes,
    }
    if "detected" in meta:
        body["detected"] = meta["detected"]
    return jsonify(body)


def _has_output(job: dict, name: str) -> bool:
    stored = job.get("outputs") or {}
    names = stored.get("outputs") if isinstance(stored, dict) else None
    return isinstance(names, list) and name in names


_PARENT_CSV = {
    "preprocess": "matrix.csv",
    "matrix_average": "average.csv",
    "matrix_subtract": "difference.csv",
}


def _usable_parent(parent: dict | None) -> bool:
    """A finished preprocess, average, or difference job that still lists its CSV."""
    if parent is None or jobs.effective_status(parent) != jobs.STATUS_FINISHED:
        return False
    name = _PARENT_CSV.get(parent.get("function"))
    return bool(name) and _has_output(parent, name)


@api_bp.route("/jobs", methods=["POST"])
def create_job():
    session_id = get_or_create_session_id()
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Request body must be a JSON object."}), 400
    function = payload.get("function")
    params = payload.get("params", {})

    if function not in FUNCTION_NAMES:
        return jsonify({"error": f"Unknown function: {function}"}), 400
    if not isinstance(params, dict):
        return jsonify({"error": "params must be an object."}), 400
    if "from_token" not in payload:
        if "csv_from_job" in params:
            return jsonify({"error": "csv_from_job is not allowed."}), 400
        from ..samples import check_sample_inputs, params_use_sample

        sample_errors = check_sample_inputs(function, params)
        if sample_errors:
            return jsonify({
                "error": next(iter(sample_errors.values())),
                "fields": sample_errors,
            }), 400
        errors = validate_params(function, params, dims=_upload_dims(function, params, session_id))
        if errors:
            return _invalid_params(errors)
        errors = check_input_files(function, params, session_id)
        if errors:
            return _invalid_params(errors)
        errors = check_job_budget(function, params, session_id)
        if errors:
            return _invalid_params(errors)
        refused = _admit_submit()
        if refused is not None:
            return refused
        job_id = jobs.create_job(
            session_id, function, params, is_sample=params_use_sample(params),
        )
        token = jobs.get_job(job_id)["token"]
        return jsonify({"job_id": job_id, "status": "queued", "token": token})

    if function not in _CHILD_FUNCTIONS:
        return jsonify({"error": "from_token is only allowed for matrix2map and shift."}), 400
    if "csv_path" in params or "csv_from_job" in params:
        return jsonify({"error": "Do not send a matrix path with from_token."}), 400
    parent = jobs.get_job_by_token(payload.get("from_token"))
    if not _usable_parent(parent):
        return _job_not_found()
    if parent.get("function") == "matrix_subtract" and function != "matrix2map":
        return jsonify({"error": "A difference result can continue only to a trajectory map."}), 400
    errors = validate_params(
        function,
        params,
        dims=dims_from_parent(parent),
        matrix_from_parent=True,
    )
    if errors:
        return _invalid_params(errors)
    errors = check_input_files(
        function, params, session_id, matrix_from_parent=True,
    )
    if errors:
        return _invalid_params(errors)
    errors = check_job_budget(
        function, params, session_id, matrix_from_parent=True,
    )
    if errors:
        return _invalid_params(errors)
    # A duplicate is 409 with no queue check and no rate event. The insert
    # repeats this lookup, so a lost race can already have recorded a rate
    # event and still answer 409.
    existing = jobs.live_child(parent["id"], function)
    if existing is not None:
        return jsonify({
            "error": "A continuation for this result already exists.",
            "token": existing["token"],
        }), 409
    refused = _admit_submit()
    if refused is not None:
        return refused
    child_params = dict(params)
    child_params["csv_from_job"] = parent["id"]
    result = jobs.create_child_job(
        session_id,
        function,
        child_params,
        parent_job_id=parent["id"],
        expires_at=parent.get("expires_at"),
        is_sample=bool(parent.get("is_sample")),
    )
    if not result["created"]:
        return jsonify({
            "error": "A continuation for this result already exists.",
            "token": result["token"],
        }), 409
    return jsonify({
        "job_id": result["job_id"],
        "status": "queued",
        "token": result["token"],
    })


def _upload_dims(function: str, params: dict, session_id: str):
    """Detected size for a map or a shift. Other jobs do not use it."""
    if function not in {"matrix2map", "shift"} or not isinstance(params, dict):
        return None
    return dims_for(session_id, params.get("csv_path"))


def _admit_submit(extra_bytes: int = 0):
    """503 storage, then 503 queue, then 429 rate. None when the insert may run.

    extra_bytes is a file this request will add, counted on the disk and
    against the data cap. The queue count and the insert are not one
    transaction. A refusal does not record a rate event. The rate key is
    the client address.
    """
    if admission.storage_is_low(extra_bytes):
        return jsonify({
            "error": "The server is temporarily out of storage. Please try again later.",
        }), 503
    if jobs.count_queued() >= config.MAX_QUEUED_JOBS:
        return jsonify({
            "error": "The job queue is full. Please try again later.",
        }), 503
    limiter = current_app.extensions["trajmap_submit_limiter"]
    key = request.remote_addr or "unknown"
    blocked, retry_after = limiter.check(
        key,
        config.SUBMIT_RATE_MAX,
        config.SUBMIT_RATE_WINDOW_SECONDS,
    )
    if blocked:
        response = jsonify({
            "error": f"You are submitting too quickly. Please wait {retry_after} seconds.",
        })
        response.status_code = 429
        response.headers["Retry-After"] = str(retry_after)
        return response
    limiter.record(key, config.SUBMIT_RATE_WINDOW_SECONDS)
    return None


def _invalid_params(errors: dict[str, str]):
    """422 with the first message and the full field map. Nothing is stored."""
    return jsonify({
        "error": next(iter(errors.values())),
        "fields": errors,
    }), 422


def _job_not_found():
    """One body for every miss, so an unknown token and a bad id look the same."""
    return jsonify({"error": "Job not found."}), 404


@api_bp.route("/jobs/<job_id>", methods=["GET"], strict_slashes=False)
def job_status(job_id: str):
    """Public status for a token. Anything else is the same 404.

    The response sets no session cookie. It sends X-Robots-Tag,
    Referrer-Policy, and Cache-Control. A trailing slash is this same view.
    """
    if not jobs.is_token(job_id):
        return _job_not_found()
    body = build_result(job_id)
    if body is None:
        return _job_not_found()
    return jsonify(body)


def _render_job(token: str):
    """The finished job for a render route, or a JSON error response.

    Unknown, expired, and unfinished jobs are the same 404 as a missing job.
    A finished job that is not a map or a shift is 400.
    """
    if not jobs.is_token(token):
        return None, _job_not_found()
    if jobs.is_tombstoned(token):
        return None, _job_not_found()
    job = jobs.get_job_by_token(token)
    if job is None or jobs.effective_status(job) != jobs.STATUS_FINISHED:
        return None, _job_not_found()
    if job.get("function") not in _RENDER_KEYS:
        return None, (jsonify({"error": _NOT_RENDERABLE}), 400)
    return job, None


def _editable_render_params(function: str, params: dict) -> dict:
    """Keep only the keys the result page edits for this function."""
    allowed = _RENDER_KEYS[function]
    return {key: params[key] for key in allowed if key in params}


def _render_matrix(job: dict):
    """The job matrix, or None when the file cannot be read."""
    from ..core import dispatcher
    from ..core import trajmap_core as core

    try:
        params = job.get("params") or {}
        if "csv_from_job" in params:
            path = dispatcher._parent_matrix_path(params.get("csv_from_job"))
        else:
            from ..samples import input_path, sample_id_of

            relative = params.get("csv_path")
            sample_id = sample_id_of(relative)
            if sample_id is not None:
                found = input_path(sample_id)
                if found is None:
                    return None
                path = str(found)
            elif isinstance(relative, str) and relative:
                # Do not call resolve_within_session: that creates the session folder.
                base = (config.SESSIONS_DIR / job["session_id"]).resolve()
                candidate = (base / relative).resolve()
                if base not in candidate.parents or not candidate.is_file():
                    return None
                path = str(candidate)
            else:
                return None
        return core.csv2matrix(path)
    except (TrajMapError, OSError, ValueError):
        return None


def _admit_render(job: dict):
    """503 storage, then 503 queue, then 429 rate. None when the insert may run.

    A queued render of this same job is replaced, so it does not fill the
    queue. A refusal does not record a rate event. The rate key is the
    client address.
    """
    if admission.storage_is_low():
        return jsonify({
            "error": "The server is temporarily out of storage. Please try again later.",
        }), 503
    latest = renders.latest_render(job["id"])
    replacing = latest is not None and latest.get("status") == renders.STATUS_QUEUED
    if not replacing and renders.count_queued() >= config.MAX_QUEUED_RENDERS:
        return jsonify({
            "error": "The render queue is full. Please try again later.",
        }), 503
    limiter = current_app.extensions["trajmap_render_limiter"]
    key = request.remote_addr or "unknown"
    blocked, retry_after = limiter.check(
        key,
        config.RENDER_RATE_MAX,
        config.RENDER_RATE_WINDOW_SECONDS,
    )
    if blocked:
        response = jsonify({
            "error": f"You are requesting renders too quickly. Please wait {retry_after} seconds.",
        })
        response.status_code = 429
        response.headers["Retry-After"] = str(retry_after)
        return response
    limiter.record(key, config.RENDER_RATE_WINDOW_SECONDS)
    return None


@api_bp.route("/jobs/<token>/renders", methods=["POST"], strict_slashes=False)
def request_render(token: str):
    """Queue one redraw. The matrix comes from the job, not from the request."""
    job, error = _render_job(token)
    if error is not None:
        return error
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get("params"), dict):
        return jsonify({
            "error": "The render request must be a JSON object with params.",
        }), 400
    matrix = _render_matrix(job)
    if matrix is None:
        return jsonify({"error": _MATRIX_GONE}), 409
    params = _editable_render_params(job["function"], body["params"])
    from ..core.dispatcher import _merged_render_params

    merged = _merged_render_params(job.get("params") or {}, params)
    errors = validate_params(
        job["function"], merged, dims=matrix.shape, matrix_from_parent=True
    )
    if errors:
        return _invalid_params(errors)
    refused = _admit_render(job)
    if refused is not None:
        return refused
    revision = renders.request_render(job["id"], params)
    return jsonify({"revision": revision, "status": "queued"}), 202


@api_bp.route("/jobs/<token>/renders/latest", methods=["GET"], strict_slashes=False)
def latest_render(token: str):
    """The newest render request and the last good render."""
    job, error = _render_job(token)
    if error is not None:
        return error
    return jsonify(latest_render_body(job))


def _serve_inline_png(mimetype: str) -> bool:
    """Open full size asks for the PNG in the tab. Other downloads stay attachments."""
    return request.args.get("inline") == "1" and mimetype == "image/png"


def _send_result_file(folder, safe_name: str):
    """One result file, with a fixed type and nosniff."""
    mimetype = _DOWNLOAD_TYPES.get(Path(safe_name).suffix.lower())
    if mimetype is None:
        return _job_not_found()
    response = send_from_directory(
        folder,
        safe_name,
        as_attachment=not _serve_inline_png(mimetype),
        download_name=safe_name,
        mimetype=mimetype,
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@api_bp.route(
    "/results/<token>/render/<revision>/<name>",
    methods=["GET"],
    strict_slashes=False,
)
def download_render(token: str, revision: str, name: str):
    """One file of the current render. Every miss is the same JSON 404."""
    found = render_output_file(token, revision, name)
    if found is None:
        return _job_not_found()
    folder, safe_name = found
    return _send_result_file(folder, safe_name)


def _preview_private(response):
    """Keep a cookie-bound preview response out of shared caches."""
    response.headers["Cache-Control"] = "no-store"
    response.headers["Vary"] = "Cookie"
    return response


def _preview_not_found():
    return _preview_private(jsonify({"error": _PREVIEW_MISSING})), 404


def _existing_preview_id():
    from flask import session as flask_session

    sid = flask_session.get("sid")
    if sessions.is_hex_id(sid):
        return sid
    return None


def _preview_matrix(analysis: str):
    from ..core import trajmap_core as core
    from ..core.dispatcher import _preview_matrix_path

    try:
        return core.csv2matrix(_preview_matrix_path(analysis))
    except (TrajMapError, OSError, ValueError):
        return None


def _admit_preview(analysis: str, preview_id: str):
    """503 storage, then 503 queue, then 429 rate. None when the insert may run."""
    if admission.storage_is_low():
        return jsonify({
            "error": "The server is temporarily out of storage. Please try again later.",
        }), 503
    latest = renders.latest_preview(analysis, preview_id)
    replacing = latest is not None and latest.get("status") == renders.STATUS_QUEUED
    if not replacing and renders.count_queued() >= config.MAX_QUEUED_RENDERS:
        return jsonify({
            "error": "The render queue is full. Please try again later.",
        }), 503
    limiter = current_app.extensions["trajmap_render_limiter"]
    key = request.remote_addr or "unknown"
    blocked, retry_after = limiter.check(
        key,
        config.RENDER_RATE_MAX,
        config.RENDER_RATE_WINDOW_SECONDS,
    )
    if blocked:
        response = jsonify({
            "error": f"You are requesting renders too quickly. Please wait {retry_after} seconds.",
        })
        response.status_code = 429
        response.headers["Retry-After"] = str(retry_after)
        return response
    limiter.record(key, config.RENDER_RATE_WINDOW_SECONDS)
    return None


@api_bp.route("/examples/<analysis>/renders", methods=["POST"], strict_slashes=False)
def request_example_preview(analysis: str):
    """Queue one example preview for this visitor. Published files stay."""
    from ..samples import EXAMPLE_KEYS, load_examples

    if analysis not in EXAMPLE_KEYS:
        return _preview_not_found()
    if analysis not in _PREVIEW_KEYS:
        return jsonify({"error": _NOT_PREVIEWABLE}), 400
    if load_examples() is None:
        return _preview_not_found()
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not isinstance(body.get("params"), dict):
        return jsonify({
            "error": "The render request must be a JSON object with params.",
        }), 400
    matrix = _preview_matrix(analysis)
    if matrix is None:
        return _preview_not_found()
    function = _PREVIEW_KEYS[analysis]
    params = _editable_render_params(function, body["params"])
    from ..core.dispatcher import EXAMPLE_RECIPES, _merged_render_params

    merged = _merged_render_params(EXAMPLE_RECIPES[analysis]["parameters"], params)
    errors = validate_params(
        function, merged, dims=matrix.shape, matrix_from_parent=True
    )
    if errors:
        return _invalid_params(errors)
    preview_id = get_or_create_session_id()
    refused = _admit_preview(analysis, preview_id)
    if refused is not None:
        return refused
    dropped = renders.forget_expired_preview(analysis, preview_id)
    if dropped:
        from ..retention import drop_preview_revisions

        drop_preview_revisions(preview_id, analysis, dropped)
    revision = renders.request_preview(analysis, preview_id, params)
    response = jsonify({"revision": revision, "status": "queued"})
    return _preview_private(response), 202


@api_bp.route("/examples/<analysis>/renders/latest", methods=["GET"], strict_slashes=False)
def latest_example_preview(analysis: str):
    """The newest preview request and the last good preview for this cookie."""
    from ..samples import EXAMPLE_KEYS

    if analysis not in EXAMPLE_KEYS or analysis not in _PREVIEW_KEYS:
        return _preview_not_found()
    preview_id = _existing_preview_id()
    if preview_id is None:
        return _preview_not_found()
    if renders.latest_preview(analysis, preview_id) is None and renders.last_good_preview(
        analysis, preview_id
    ) is None:
        return _preview_private(jsonify({"latest": None, "last_good": None}))
    return _preview_private(jsonify(latest_preview_body(analysis, preview_id)))


@api_bp.route(
    "/examples/<analysis>/renders/<revision>/<name>",
    methods=["GET"],
    strict_slashes=False,
)
def download_example_preview(analysis: str, revision: str, name: str):
    """One file of this visitor's current preview. Every miss is the same 404."""
    from ..samples import EXAMPLE_KEYS

    if analysis not in EXAMPLE_KEYS or analysis not in _PREVIEW_KEYS:
        return _preview_not_found()
    preview_id = _existing_preview_id()
    if preview_id is None:
        return _preview_not_found()
    found = preview_output_file(analysis, preview_id, revision, name)
    if found is None:
        return _preview_not_found()
    folder, safe_name = found
    mimetype = _DOWNLOAD_TYPES.get(Path(safe_name).suffix.lower())
    if mimetype is None:
        return _preview_not_found()
    response = send_from_directory(
        folder,
        safe_name,
        as_attachment=not _serve_inline_png(mimetype),
        download_name=safe_name,
        mimetype=mimetype,
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return _preview_private(response)


@api_bp.route("/results/<path:rest>", strict_slashes=False)
def download_by_token(rest: str):
    """One public file for a finished job. Every miss is the same 404.

    A path converter catches a missing name, an extra segment, and a
    trailing slash, so those are not Flask's ordinary 404. The old
    /results/files/... URL is extra segments of this same view.
    """
    parts = rest.split("/")
    if len(parts) != 2 or not all(parts):
        return _job_not_found()
    token, name = parts
    found = output_file(token, name)
    if found is None:
        return _job_not_found()
    folder, safe_name = found
    return _send_result_file(folder, safe_name)
