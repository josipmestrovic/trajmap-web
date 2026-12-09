"""Session handling: a UUID cookie with no login, a directory on disk,
and a JSON log of calls so a run can be repeated.

The cookie lifetime matches the retention period and slides on each request.
.last_seen is refreshed only when the session directory already exists, so a
visit that never uploaded does not create folders. It is rewritten about
every 10 minutes, and static files do not refresh it. Cleanup treats that
file as activity.
"""

import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from flask import session as flask_session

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
