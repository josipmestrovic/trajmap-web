"""Session handling: a UUID cookie with no login, a directory on disk,
and a JSON log of calls so a run can be repeated.

The cookie lifetime matches the retention period and slides on each ordinary
request. A token request is skipped in the request hook and when the cookie
is saved, so an existing cookie is not sent again.
.last_seen is refreshed only when the session directory already exists, so a
visit that never uploaded does not create folders. It is rewritten about
every 10 minutes, and static files do not refresh it. Cleanup treats that
file as activity.
"""

import json
import re
import uuid
from datetime import datetime, timedelta, timezone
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


_LAST_SEEN_REFRESH = timedelta(minutes=10)


def touch_last_seen(session_id: str) -> None:
    """Update .last_seen when it is missing or older than about 10 minutes.

    Do nothing when this session has no directory yet.
    """
    folder = config.SESSIONS_DIR / session_id
    if not folder.is_dir():
        return
    marker = folder / ".last_seen"
    if marker.is_file():
        modified = datetime.fromtimestamp(marker.stat().st_mtime, timezone.utc)
        if datetime.now(timezone.utc) - modified < _LAST_SEEN_REFRESH:
            return
    marker.write_text(datetime.now(timezone.utc).isoformat(), encoding="utf-8")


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

    The result page and the token download are always token requests,
    including a 32-hex string, junk, and a request whose view args are
    missing. The job API is a token request only when the id is not a
    32-hex session job. An unmatched URL has no view args, and that is
    not a token request.

    The lookup limit counts a request exactly when this function is true.
    Later token routes add their endpoints here. This function is the
    only check, and it reads the route, not a flag set by the view.
    """
    from flask import request

    if request.endpoint in {"pages.result_page", "api.download_by_token"}:
        return True
    if request.endpoint != "api.job_status":
        return False
    view_args = request.view_args
    if not view_args or "job_id" not in view_args:
        return False
    return not is_hex_id(view_args["job_id"])


class TokenBypassSessionInterface(SecureCookieSessionInterface):
    """Skip saving the cookie on a token request or a static file.

    Sessions are permanent, and Flask refreshes that cookie on every
    response. Returning here leaves the response untouched, so a browser
    that already has a cookie does not get Set-Cookie again. Pages and
    the 32-hex job route still slide the cookie.
    """

    def save_session(self, app, session, response):
        from flask import request

        if request.endpoint == "static" or is_token_request():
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
