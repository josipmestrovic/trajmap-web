"""Session handling: a UUID cookie with no login, a directory on disk,
and a JSON log of calls so a run can be repeated.

The cookie lifetime matches how long a submitted job's files are kept,
and it slides on each ordinary request. A token request is skipped in the
request hook and when the cookie is saved, so an existing cookie is not
sent again. A visit that never uploaded does not create folders.
"""

import json
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from flask import session as flask_session
from flask.sessions import SecureCookieSessionInterface

from . import config


def get_or_create_session_id() -> str:
    sid = flask_session.get("sid")
    if not sid:
        sid = uuid.uuid4().hex
        flask_session["sid"] = sid
        flask_session.permanent = True
    return sid


def session_dir(session_id: str) -> Path:
    d = config.SESSIONS_DIR / session_id
    (d / "uploads").mkdir(parents=True, exist_ok=True)
    (d / "results").mkdir(parents=True, exist_ok=True)
    return d


def resolve_within_session(session_id: str, relative_path: str) -> Path:
    """Turn "uploads/x.csv" or "results/<job>/y.csv" into an absolute path.

    A value that is not a string is a ValueError. The dispatcher turns that
    into a message naming the parameter. User input is never used as a path
    outside the session directory.
    """
    if not isinstance(relative_path, str):
        raise ValueError("must be a file path.")
    base = session_dir(session_id).resolve()
    candidate = (base / relative_path).resolve()
    if base not in candidate.parents and candidate != base:
        raise ValueError("Path is outside the session directory.")
    return candidate


_HEX_ID = re.compile(r"^[0-9a-fA-F]{32}$")


def is_hex_id(value: str) -> bool:
    """True for the 32-character ids this app creates with uuid4().hex."""
    return isinstance(value, str) and _HEX_ID.fullmatch(value) is not None


def is_token_request() -> bool:
    """True for a public token URL.

    The result page, the token download, and every job-status request are
    token requests, including a 32-hex string, junk, and a request whose
    view args are missing. An unmatched URL has no view args, and that is
    not a token request.

    The lookup limit counts a request exactly when this function is true.
    Later token routes add their endpoints here. This function is the
    only check, and it reads the route, not a flag set by the view.
    """
    from flask import request

    if request.endpoint in {
        "pages.result_page",
        "api.download_by_token",
        "api.job_status",
        "api.request_render",
        "api.latest_render",
        "api.download_render",
    }:
        return True
    return False


def is_public_sample_request() -> bool:
    """True for a public sample URL.

    These pages send no session cookie. They are not token requests, so a
    miss does not count toward the lookup limit and the response does not
    get the token privacy headers.
    """
    from flask import request

    return request.endpoint in {
        "api.list_samples",
        "pages.samples_page",
        "pages.download_sample_file",
        "pages.download_sample_bundle",
        "pages.example_page",
        "pages.download_example_file",
    }


def is_preview_read_request() -> bool:
    """True for a preview latest or download request.

    These reads use an existing session cookie. They do not create one.
    A miss is not a token lookup.
    """
    from flask import request

    return request.endpoint in {
        "api.latest_example_preview",
        "api.download_example_preview",
    }


class TokenBypassSessionInterface(SecureCookieSessionInterface):
    """Skip saving the cookie on a token request or a static file.

    Sessions are permanent, and Flask refreshes that cookie on every
    response. Returning here leaves the response untouched, so a browser
    that already has a cookie does not get Set-Cookie again. Ordinary
    pages still slide the cookie. A job-status URL does not, including
    one that uses a 32-hex id.
    """

    def save_session(self, app, session, response):
        from flask import request

        if (
            request.endpoint == "static"
            or is_token_request()
            or is_public_sample_request()
            or is_preview_read_request()
        ):
            return
        super().save_session(app, session, response)


def existing_job_results_dir(session_id: str, job_id: str) -> Path | None:
    """Result folder for one job, or None. Does not create directories."""
    if not is_hex_id(session_id) or not is_hex_id(job_id):
        return None
    root = (config.SESSIONS_DIR / session_id / "results").resolve()
    folder = (root / job_id).resolve()
    if root not in folder.parents or not folder.is_dir():
        return None
    return folder


def job_results_dir(session_id: str, job_id: str) -> Path:
    d = session_dir(session_id) / "results" / job_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def append_log(session_id: str, entry: dict) -> None:
    log_path = session_dir(session_id) / "session.json"
    data = {"jobs": []}
    if log_path.exists():
        try:
            data = json.loads(log_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            data = {"jobs": []}
    entry = {**entry, "logged_at": datetime.now(timezone.utc).isoformat()}
    data.setdefault("jobs", []).append(entry)
    log_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
