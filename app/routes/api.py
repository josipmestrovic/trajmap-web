"""JSON API used by the frontend: limits, upload, job create/status, the session's
reusable matrices, sample data, and result download. started_at uses
jobs.format_utc_timestamp, the same UTC form as the results page.

GET /api/jobs/<token> returns result_view.build_result and does not check
the session. That response sets no cookie and sends the privacy headers.
The 32-hex GET stays session-bound and is unchanged.

GET /api/results/<token>/<name> sends one file of a finished job. Every
miss is the same JSON 404, including an expired job. The response sets no
cookie, sends the privacy headers, and sets X-Content-Type-Options to
nosniff. The type comes from the extension, not from the operating system.
The older /api/results/files/... route stays session-bound.
"""

from __future__ import annotations

import uuid
from pathlib import Path

from flask import Blueprint, jsonify, request, send_from_directory

from .. import config, jobs, sessions
from ..limits import current_limits
from ..result_view import build_result, output_file
from ..core.dispatcher import FUNCTION_NAMES
from ..core.sample_data import get_sample_csv_path
from ..sessions import get_or_create_session_id

api_bp = Blueprint("api", __name__)

_DOWNLOAD_TYPES = {
    ".png": "image/png",
    ".csv": "text/csv",
    ".pdb": "chemical/x-pdb",
}


@api_bp.route("/limits", methods=["GET"])
def limits():
    """Numbers for the limits panel. File limits and the average cap are not enforced yet."""
    return jsonify(current_limits())


@api_bp.route("/upload", methods=["POST"])
def upload():
    """Save one upload. Werkzeug spills it to a temp file after 500 KB.

    save() copies that file in 16 KB pieces, so the body is not held in RAM.
    The temp file lives in TMPDIR (otherwise /tmp) until the copy finishes,
    so the disk needs room for the temp copy and the saved file together.
    """
    session_id = get_or_create_session_id()
    file = request.files.get("file")
    if file is None or file.filename == "":
        return jsonify({"error": "No file was attached."}), 400

    ext = Path(file.filename).suffix.lstrip(".").lower()
    if ext not in config.ALLOWED_UPLOAD_EXTENSIONS:
        return jsonify({
            "error": f"Extension '.{ext}' is not allowed. Allowed: "
                     f"{sorted(config.ALLOWED_UPLOAD_EXTENSIONS)}"
        }), 400

    safe_name = f"{uuid.uuid4().hex}_{Path(file.filename).name}"
    dest = sessions.session_dir(session_id) / "uploads" / safe_name
    file.save(dest)

    return jsonify({"path": f"uploads/{safe_name}"})


@api_bp.route("/jobs", methods=["POST"])
def create_job():
    session_id = get_or_create_session_id()
    payload = request.get_json(silent=True) or {}
    function = payload.get("function")
    params = payload.get("params", {})

    if function not in FUNCTION_NAMES:
        return jsonify({"error": f"Unknown function: {function}"}), 400
    if not isinstance(params, dict):
        return jsonify({"error": "params must be an object."}), 400

    job_id = jobs.create_job(session_id, function, params)
    token = jobs.get_job(job_id)["token"]
    return jsonify({"job_id": job_id, "status": "queued", "token": token})


def _job_not_found():
    """One body for every miss, so an unknown token and a bad id look the same."""
    return jsonify({"error": "Job not found."}), 404


@api_bp.route("/jobs/<job_id>", methods=["GET"], strict_slashes=False)
def job_status(job_id: str):
    """A 32-hex id stays session-bound. A token is the public view.

    The token response sets no session cookie. It sends X-Robots-Tag,
    Referrer-Policy, and Cache-Control. The 32-hex response does not.
    A trailing slash is this same view. It is not a separate response,
    so it cannot set a cookie on its own.
    """
    if jobs.is_token(job_id):
        body = build_result(job_id)
        if body is None:
            return _job_not_found()
        return jsonify(body)
    if not sessions.is_hex_id(job_id):
        return _job_not_found()
    session_id = get_or_create_session_id()
    job = jobs.get_job(job_id)
    if job is None or job["session_id"] != session_id:
        return _job_not_found()
    return jsonify({
        "job_id": job["id"],
        "session_id": job["session_id"],
        "function": job["function"],
        "status": job["status"],
        "outputs": job["outputs"],
        "error_message": job["error_message"],
        "started_at": jobs.format_utc_timestamp(job["started_at"]),
    })


@api_bp.route("/matrices", methods=["GET"])
def list_matrices():
    session_id = get_or_create_session_id()
    return jsonify({"matrices": jobs.list_matrices(session_id)})


@api_bp.route("/sample", methods=["POST"])
def load_sample():
    session_id = get_or_create_session_id()
    sample_path = get_sample_csv_path()
    dest_name = f"{uuid.uuid4().hex}_sample_matrix.csv"
    dest = sessions.session_dir(session_id) / "uploads" / dest_name
    dest.write_bytes(Path(sample_path).read_bytes())

    job_id = jobs.create_job(session_id, "matrix2map", {
        "csv_path": f"uploads/{dest_name}",
        "title": "Sample data",
    })
    token = jobs.get_job(job_id)["token"]
    return jsonify({"job_id": job_id, "token": token})


@api_bp.route("/results/files/<session_id>/<job_id>/<path:filename>")
def download_result(session_id: str, job_id: str, filename: str):
    """Send one result file. A bad id, another session, or a missing folder is 404.

    The folder is not created. A name that is not a single file in that folder
    is also 404, including .. and encoded dots.
    """
    current_session = get_or_create_session_id()
    not_found = jsonify({"error": "Job not found."})
    if session_id != current_session or not sessions.is_hex_id(session_id):
        return not_found, 404
    if not sessions.is_hex_id(job_id):
        return not_found, 404
    job = jobs.get_job(job_id)
    if job is None or job["session_id"] != session_id:
        return not_found, 404
    directory = sessions.existing_job_results_dir(session_id, job_id)
    if directory is None:
        return not_found, 404
    plain_name = Path(filename).name
    if plain_name != filename or plain_name in {"", ".", ".."}:
        return not_found, 404
    return send_from_directory(directory, plain_name)


@api_bp.route("/results/<path:rest>", strict_slashes=False)
def download_by_token(rest: str):
    """One public file for a finished job. Every miss is the same 404.

    A path converter catches a missing name, an extra segment, and a
    trailing slash, so those are not Flask's ordinary 404. The old
    /results/files/... route is more specific and still wins for its URLs.
    """
    parts = rest.split("/")
    if len(parts) != 2 or not all(parts):
        return _job_not_found()
    token, name = parts
    found = output_file(token, name)
    if found is None:
        return _job_not_found()
    folder, safe_name = found
    mimetype = _DOWNLOAD_TYPES.get(Path(safe_name).suffix.lower())
    if mimetype is None:
        return _job_not_found()
    response = send_from_directory(
        folder,
        safe_name,
        as_attachment=True,
        download_name=safe_name,
        mimetype=mimetype,
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response
