"""Server-rendered pages (Jinja). No frontend build step."""

from __future__ import annotations

from flask import Blueprint, render_template

from .. import jobs
from ..sessions import get_or_create_session_id

pages_bp = Blueprint("pages", __name__)


@pages_bp.route("/")
def landing():
    return render_template("landing.html")


@pages_bp.route("/analyze")
def analyze():
    return render_template("analyze.html")


@pages_bp.route("/results/<job_id>")
def results(job_id: str):
    """One job. started_at_iso matches the API clock string."""
    job = jobs.get_job(job_id)
    session_id = get_or_create_session_id()
    # The result URL can be bookmarked, but another user's job id must not reveal their files.
    if job is not None and job["session_id"] != session_id:
        job = None
    started_at = None if job is None else job.get("started_at")
    return render_template(
        "results.html",
        job=job,
        job_id=job_id,
        started_at_iso=jobs.format_utc_timestamp(started_at),
    )


@pages_bp.route("/help")
def help_page():
    return render_template("help.html")
