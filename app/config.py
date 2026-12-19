"""Paths, limits, and retention in one place, so they are easy to find and change.

Job timeouts, the kill grace, and the cleanup interval have environment
overrides. The worker is what enforces them. A server start must set
TRAJMAP_SECRET_KEY; python run.py may use the public fallback.
"""

import os
import re
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
SESSIONS_DIR = DATA_DIR / "sessions"
DB_PATH = DATA_DIR / "trajmap.db"

# No login. The session cookie carries only an unguessable id.
# python run.py may use this public fallback. A server start must not.
DEV_SECRET_KEY = "dev-only-change-me"


def require_secret_key(dev: bool) -> str:
    """Return the session secret. A server start must set TRAJMAP_SECRET_KEY.

    The error names the variable and how to generate a value. It does not
    include the key.
    """
    raw = os.environ.get("TRAJMAP_SECRET_KEY")
    if raw is not None:
        raw = raw.strip()
    if dev:
        return raw or DEV_SECRET_KEY
    if not raw or raw == DEV_SECRET_KEY or len(raw) < 32:
        raise RuntimeError(
            "TRAJMAP_SECRET_KEY must be set to a long random string. "
            'Generate one with: python -c "import secrets; print(secrets.token_hex(32))"'
        )
    return raw


def env_int(name: str, default: int, *, minimum: int, maximum: int | None = None) -> int:
    """Read an integer env var. Unset means the default.

    A blank value, text, a float, a Unicode digit, or a number outside the
    range is a startup error. Only ASCII digits are accepted. The message
    names this variable and the allowed range. It does not include the
    rejected text or any other environment value.
    """
    raw = os.environ.get(name)
    if raw is None:
        return default
    text = raw.strip()
    if re.fullmatch(r"-?[0-9]+", text) is None:
        raise RuntimeError(_integer_range_message(name, minimum, maximum))
    value = int(text)
    if value < minimum or (maximum is not None and value > maximum):
        raise RuntimeError(_integer_range_message(name, minimum, maximum))
    return value


def _integer_range_message(name: str, minimum: int, maximum: int | None) -> str:
    if maximum is None:
        return f"{name} must be a whole number of at least {minimum}."
    return f"{name} must be a whole number from {minimum} to {maximum}."


def env_flag(name: str, default: bool) -> bool:
    """Read a boolean env var. Unset means the default. A blank value is an error.

    Accepted words are 1/true/yes and 0/false/no. Anything else is a startup error.
    """
    raw = os.environ.get(name)
    if raw is None:
        return default
    if raw.strip() == "":
        raise RuntimeError(f"{name} must be 1, true, yes, 0, false, or no.")
    value = raw.strip().lower()
    if value in {"1", "true", "yes"}:
        return True
    if value in {"0", "false", "no"}:
        return False
    raise RuntimeError(f"{name} must be 1, true, yes, 0, false, or no.")


# Placeholder until the client gives values. Shown by GET /api/limits.
# Enforced on upload. The request cap is one MiB above this, for multipart overhead.
MAX_FILE_MIB = env_int("TRAJMAP_MAX_FILE_MIB", 2048, minimum=1)
MAX_JOB_INPUT_MIB = env_int("TRAJMAP_MAX_JOB_INPUT_MIB", 4096, minimum=1)
MAX_FILES_PER_JOB = env_int("TRAJMAP_MAX_FILES_PER_JOB", 20, minimum=1)
# Enforced when a job is submitted and again in the worker. Lowering it
# fails a job already queued with more matrices. The analyze page reads
# this value from GET /api/limits and falls back to eight if that fails.
MAX_AVERAGE_MATRICES = env_int("TRAJMAP_MAX_AVERAGE_MATRICES", 8, minimum=2)
# Placeholder until the client gives a value. Not shown by GET /api/limits.
# An explicit map tick step that would draw more marks than this is rejected,
# including a minor step derived from an explicit major step. The x count
# includes the reference column and the core's pad column.
# Automatic ticks are chosen inside the default. An explicit shift tick
# step is capped the same way once the axis span is known.
MAX_TICKS = env_int("TRAJMAP_MAX_TICKS", 100, minimum=1)
ALLOWED_UPLOAD_EXTENSIONS = {"pdb", "gro", "xtc", "nc", "csv"}
# Order is the order named in the 400 message. No role uses the set above.
UPLOAD_ROLE_EXTENSIONS = {
    "topology": ("pdb", "gro"),
    "trajectory": ("xtc", "nc", "pdb"),
    "matrix": ("csv",)
}

SESSION_RETENTION_DAYS = env_int("TRAJMAP_RETENTION_DAYS", 7, minimum=1)  # days a submitted job's files are kept
JOB_TIMEOUT_SECONDS = env_int("TRAJMAP_JOB_TIMEOUT", 30 * 60, minimum=1)  # map, shift, average, difference, and validate
PREPROCESS_TIMEOUT_SECONDS = env_int("TRAJMAP_PREPROCESS_TIMEOUT", 2 * 60 * 60, minimum=1)  # preprocess loads the whole trajectory
JOB_KILL_GRACE_SECONDS = env_int("TRAJMAP_JOB_KILL_GRACE_SECONDS", 5, minimum=0)  # seconds after terminate before kill
CLEANUP_INTERVAL_MINUTES = env_int("TRAJMAP_CLEANUP_INTERVAL_MINUTES", 60, minimum=1)  # minutes between cleanup runs

# Hours. An upload that no job references is deleted after this.
ORPHAN_UPLOAD_TTL_HOURS = env_int("TRAJMAP_ORPHAN_UPLOAD_TTL_HOURS", 24, minimum=1)
# Days a deleted token still answers expired, counted from deleted_at.
TOMBSTONE_DAYS = env_int("TRAJMAP_TOMBSTONE_DAYS", 90, minimum=1)

# Placeholder until the client gives a value. Not shown by GET /api/limits.
# A token lookup from one address is refused after this many 404s.
LOOKUP_FAILURE_MAX = env_int("TRAJMAP_LOOKUP_FAILURE_MAX", 20, minimum=1)
# Placeholder until the client gives a value. Not shown by GET /api/limits.
# Seconds that those 404s stay counted.
LOOKUP_WINDOW_SECONDS = env_int("TRAJMAP_LOOKUP_WINDOW_SECONDS", 600, minimum=1)

WORKER_POLL_INTERVAL_SECONDS = 2

# Colormap codes TM_CORE.matrix2map accepts: 0 magma, 1 seismic,
# 2 viridis_capped, 3 seismic_capped, 4 viridis_segmented.
# Code 5 (Greys) is not in the core. turbo (6) and the joke map (666) stay out.
ALLOWED_CMAP_CODES = {0, 1, 2, 3, 4}
ALLOWED_GRAPH_COLORS = {"black", "blue", "red", "green", "orange", "purple", "gray"}

MATRIX_MAX_DIM = 10_000  # reject an oversized CSV

# Placeholder until the client gives a value. Not shown by GET /api/limits.
# How many uploads one session may have in flight. The key is the session id.
MAX_CONCURRENT_UPLOADS = env_int("TRAJMAP_MAX_CONCURRENT_UPLOADS", 2, minimum=1)
# Placeholder until the client gives a value. Not shown by GET /api/limits.
# Caps every session together, so a new session cannot dodge the per-session cap.
MAX_CONCURRENT_UPLOADS_GLOBAL = env_int(
    "TRAJMAP_MAX_CONCURRENT_UPLOADS_GLOBAL", 4, minimum=1
)
# Placeholder until the client gives a value. Not shown by GET /api/limits.
UPLOAD_RATE_MAX = env_int("TRAJMAP_UPLOAD_RATE_MAX", 30, minimum=1)
UPLOAD_RATE_WINDOW_SECONDS = env_int(
    "TRAJMAP_UPLOAD_RATE_WINDOW_SECONDS", 60, minimum=1
)
# Placeholder until the client gives a value. Not shown by GET /api/limits.
MAX_QUEUED_JOBS = env_int("TRAJMAP_MAX_QUEUED_JOBS", 20, minimum=1)
SUBMIT_RATE_MAX = env_int("TRAJMAP_SUBMIT_RATE_MAX", 10, minimum=1)
SUBMIT_RATE_WINDOW_SECONDS = env_int(
    "TRAJMAP_SUBMIT_RATE_WINDOW_SECONDS", 60, minimum=1
)
# Placeholder until the client gives a value. Not shown by GET /api/limits.
# Queued renders whose job has not expired. A new request for the same job
# replaces that job's queued render, so it does not add to this count.
MAX_QUEUED_RENDERS = env_int("TRAJMAP_MAX_QUEUED_RENDERS", 20, minimum=1)
# Placeholder until the client gives a value. Not shown by GET /api/limits.
# Higher than the job submit rate, because the result page posts after a short pause.
RENDER_RATE_MAX = env_int("TRAJMAP_RENDER_RATE_MAX", 60, minimum=1)
RENDER_RATE_WINDOW_SECONDS = env_int(
    "TRAJMAP_RENDER_RATE_WINDOW_SECONDS", 60, minimum=1
)
# Placeholder until the client gives a value. Not shown by GET /api/limits.
# Hours an example preview is kept. Cleanup deletes an expired preview.
SAMPLE_PREVIEW_TTL_HOURS = env_int("TRAJMAP_SAMPLE_PREVIEW_TTL_HOURS", 24, minimum=1)
# Placeholder until the client gives a value. Not shown by GET /api/limits.
MAX_TOTAL_DATA_GIB = env_int("TRAJMAP_MAX_TOTAL_DATA_GIB", 50, minimum=1)
MIN_FREE_DISK_GIB = env_int("TRAJMAP_MIN_FREE_DISK_GIB", 2, minimum=1)
# Placeholder until the client gives a value. Not shown by GET /api/limits.
# A larger matrix CSV is stored without counting residues and frames.
CSV_INSPECT_MAX_MIB = env_int("TRAJMAP_CSV_INSPECT_MAX_MIB", 200, minimum=1)
# Placeholder until the client gives a value. Not shown by GET /api/limits.
# Inputs plus this job's results. Must be greater than the job input cap.
MAX_JOB_WORKSPACE_MIB = env_int("TRAJMAP_MAX_JOB_WORKSPACE_MIB", 8192, minimum=1)
# Placeholder until the client gives a value. Not shown by GET /api/limits.
# Linux only: resident memory of the job's process group.
JOB_MEMORY_LIMIT_MIB = env_int("TRAJMAP_JOB_MEMORY_LIMIT_MIB", 8192, minimum=1)


def check_settings() -> None:
    """Reject a combination of limits that cannot be applied.

    The attributes are read now, so a test can monkeypatch them.
    """
    if MAX_FILE_MIB > MAX_JOB_INPUT_MIB:
        raise RuntimeError(
            "TRAJMAP_MAX_FILE_MIB must not be greater than "
            "TRAJMAP_MAX_JOB_INPUT_MIB."
        )
    if MAX_CONCURRENT_UPLOADS > MAX_CONCURRENT_UPLOADS_GLOBAL:
        raise RuntimeError(
            "TRAJMAP_MAX_CONCURRENT_UPLOADS must not be greater than "
            "TRAJMAP_MAX_CONCURRENT_UPLOADS_GLOBAL."
        )
    if CSV_INSPECT_MAX_MIB > MAX_FILE_MIB:
        raise RuntimeError(
            "TRAJMAP_CSV_INSPECT_MAX_MIB must not be greater than "
            "TRAJMAP_MAX_FILE_MIB."
        )
    if MAX_JOB_WORKSPACE_MIB <= MAX_JOB_INPUT_MIB:
        raise RuntimeError(
            "TRAJMAP_MAX_JOB_WORKSPACE_MIB must be greater than "
            "TRAJMAP_MAX_JOB_INPUT_MIB."
        )


def content_length_bytes() -> int:
    """Request cap, read when the app is built so a patched file limit applies."""
    return (MAX_FILE_MIB + 1) * 1024 * 1024


def ensure_directories() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "sample-previews").mkdir(parents=True, exist_ok=True)
