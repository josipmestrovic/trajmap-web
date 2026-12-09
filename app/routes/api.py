"""JSON API used by the frontend: upload, job create/status, the session's
reusable matrices, sample data, and result download. Paths are checked with
sessions.resolve_within_session. started_at is UTC with milliseconds and a
Z so the browser clock can parse it.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path

from flask import Blueprint, jsonify, request, send_from_directory

from .. import config, jobs, sessions
from ..core.dispatcher import FUNCTION_NAMES
from ..core.sample_data import get_sample_csv_path
from ..sessions import get_or_create_session_id

api_bp = Blueprint("api", __name__)


def _utc_millis(value: str | None) -> str | None:
    """UTC timestamp with milliseconds and a Z suffix."""
    if not value:
        return value
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    else:
        parsed = parsed.astimezone(timezone.utc)
    return parsed.strftime("%Y-%m-%dT%H:%M:%S.") + f"{parsed.microsecond // 1000:03d}Z"


@api_bp.route("/upload", methods=["POST"])
def upload():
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
    return jsonify({"job_id": job_id, "status": "queued"})


@api_bp.route("/jobs/<job_id>", methods=["GET"])
def job_status(job_id: str):
    session_id = get_or_create_session_id()
    job = jobs.get_job(job_id)
    if job is None or job["session_id"] != session_id:
        return jsonify({"error": "Job not found."}), 404
    return jsonify({
        "job_id": job["id"],
        "session_id": job["session_id"],
        "function": job["function"],
        "status": job["status"],
        "outputs": job["outputs"],
        "error_message": job["error_message"],
        "started_at": _utc_millis(job["started_at"]),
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
    return jsonify({"job_id": job_id})


@api_bp.route("/results/files/<session_id>/<job_id>/<path:filename>")
def download_result(session_id: str, job_id: str, filename: str):
    current_session = get_or_create_session_id()
    if session_id != current_session:
        return jsonify({"error": "You do not have access to this file."}), 403
    directory = sessions.job_results_dir(session_id, job_id)
    return send_from_directory(directory, filename)
