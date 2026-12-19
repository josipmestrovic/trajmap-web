"""Thin SQLite layer. One file is the whole database, with no ORM.
WAL lets the web process and the worker use the database at the same time.

SCHEMA is version 0. Later changes are functions in MIGRATIONS.
The schema version is PRAGMA user_version. init_db applies pending
migrations when the web app and the worker start. Migrations only add
columns and tables. Version 2 adds the renders table and jobs.render_json.
Version 3 adds jobs.is_sample. Version 4 adds renders.example_key and
renders.preview_id for example previews. A user_version newer than this
code is left unchanged.

A backup must copy a file that already exists. sqlite3.connect creates
an empty database if the path is missing, so check first: Test-Path
data\\trajmap.db on Windows, test -f data/trajmap.db on the server.
"""

import logging
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from . import config

logger = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    function TEXT NOT NULL,
    params_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    outputs_json TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_status_created ON jobs (status, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_session ON jobs (session_id);
"""


def get_connection() -> sqlite3.Connection:
    config.ensure_directories()
    conn = sqlite3.connect(config.DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def migration_1(conn: sqlite3.Connection) -> None:
    """Add the token, expiry, parent and error code columns and the tombstones table, and backfill token and expires_at for existing jobs. create_job writes those fields for jobs created after this."""
    conn.execute("ALTER TABLE jobs ADD COLUMN token TEXT")
    conn.execute("ALTER TABLE jobs ADD COLUMN expires_at TEXT")
    conn.execute("ALTER TABLE jobs ADD COLUMN parent_job_id TEXT")
    conn.execute("ALTER TABLE jobs ADD COLUMN error_code TEXT")
    conn.execute("CREATE UNIQUE INDEX idx_jobs_token ON jobs(token)")
    conn.execute(
        "CREATE TABLE tombstones ("
        "token_hash TEXT PRIMARY KEY, "
        "expired_at TEXT NOT NULL, "
        "deleted_at TEXT NOT NULL)"
    )
    _backfill_tokens(conn)


def _backfill_tokens(conn: sqlite3.Connection) -> None:
    """Give every existing job a token and an expiry. create_job does that for jobs created later."""
    days = config.SESSION_RETENTION_DAYS
    rows = conn.execute("SELECT id, created_at FROM jobs").fetchall()
    for row in rows:
        job_id = row["id"]
        try:
            created = datetime.fromisoformat(row["created_at"])
        except (TypeError, ValueError):
            logger.warning("Job %s has a created_at that cannot be parsed.", job_id)
            expires = datetime.now(timezone.utc)
        else:
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            expires = created + timedelta(days=days)
        conn.execute(
            "UPDATE jobs SET token = ?, expires_at = ? WHERE id = ?",
            (secrets.token_urlsafe(32), expires.isoformat(), job_id),
        )


def migration_2(conn: sqlite3.Connection) -> None:
    """Add the renders table and jobs.render_json. Existing jobs stay, with no render yet."""
    conn.execute(
        "CREATE TABLE renders ("
        "id INTEGER PRIMARY KEY, "
        "job_id TEXT REFERENCES jobs(id) ON DELETE CASCADE, "
        "revision INTEGER NOT NULL, "
        "params_json TEXT NOT NULL, "
        "status TEXT NOT NULL DEFAULT 'queued' "
        "CHECK (status IN ('queued', 'running', 'finished', 'failed', 'superseded')), "
        "created_at TEXT NOT NULL, "
        "started_at TEXT, "
        "finished_at TEXT, "
        "error_message TEXT)"
    )
    conn.execute(
        "CREATE INDEX idx_renders_status_created ON renders (status, created_at)"
    )
    conn.execute(
        "CREATE UNIQUE INDEX idx_renders_job_revision "
        "ON renders (job_id, revision) WHERE job_id IS NOT NULL"
    )
    conn.execute("ALTER TABLE jobs ADD COLUMN render_json TEXT")


def migration_3(conn: sqlite3.Connection) -> None:
    """Add jobs.is_sample. Existing jobs stay ordinary jobs."""
    conn.execute("ALTER TABLE jobs ADD COLUMN is_sample INTEGER NOT NULL DEFAULT 0")


def migration_4(conn: sqlite3.Connection) -> None:
    """Add example preview columns to renders. Existing job renders stay unchanged."""
    conn.execute("ALTER TABLE renders ADD COLUMN example_key TEXT")
    conn.execute("ALTER TABLE renders ADD COLUMN preview_id TEXT")
    conn.execute(
        "CREATE UNIQUE INDEX idx_renders_preview_revision "
        "ON renders (example_key, preview_id, revision) "
        "WHERE job_id IS NULL AND example_key IS NOT NULL AND preview_id IS NOT NULL"
    )


# One function per schema version, in order. Version 0 is SCHEMA above.
MIGRATIONS: list = [migration_1, migration_2, migration_3, migration_4]


def migrate(conn: sqlite3.Connection) -> None:
    """Apply every pending migration in one transaction.

    executescript() commits on its own, so this uses execute(), one
    statement per call. A database from newer code, after a rollback of
    this code, has a user_version above len(MIGRATIONS). That file is
    left as it is and this function does not raise.
    """
    previous = conn.isolation_level
    conn.isolation_level = None
    try:
        conn.execute("PRAGMA busy_timeout = 30000")
        conn.execute("BEGIN IMMEDIATE")
        try:
            version = int(conn.execute("PRAGMA user_version").fetchone()[0])
            if version > len(MIGRATIONS):
                conn.execute("COMMIT")
                return
            for index, step in enumerate(MIGRATIONS[version:], start=version + 1):
                step(conn)
                conn.execute(f"PRAGMA user_version = {int(index)}")
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
    finally:
        conn.isolation_level = previous


def _is_locked(exc: BaseException) -> bool:
    text = str(exc).lower()
    return "locked" in text or "busy" in text


def init_db() -> None:
    """Create version 0 if needed, then migrate. Two starts may race.

    The migration itself waits inside BEGIN IMMEDIATE. Opening the file
    and applying SCHEMA can still fail with "database is locked" before
    that transaction, so those steps are tried again.
    """
    last_error = None
    for attempt in range(20):
        try:
            conn = get_connection()
        except sqlite3.OperationalError as exc:
            if not _is_locked(exc) or attempt == 19:
                raise
            last_error = exc
            time.sleep(0.05)
            continue
        try:
            try:
                conn.executescript(SCHEMA)
                conn.commit()
                migrate(conn)
                return
            except sqlite3.OperationalError as exc:
                if not _is_locked(exc) or attempt == 19:
                    raise
                last_error = exc
        finally:
            conn.close()
        time.sleep(0.05)
    raise last_error
