"""Thin SQLite layer. One file is the whole database, with no ORM.
WAL lets the web process and the worker use the database at the same time.

SCHEMA is version 0. Later changes are functions in MIGRATIONS.
init_db applies them when the web app and the worker start.
A user_version newer than this code is left unchanged.
"""

import sqlite3

from . import config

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
    """Add the token columns. They stay unused until a later change writes them."""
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


# One function per schema version, in order. Version 0 is SCHEMA above.
MIGRATIONS: list = [migration_1]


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
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.isolation_level = previous


def init_db() -> None:
    conn = get_connection()
    try:
        conn.executescript(SCHEMA)
        conn.commit()
        migrate(conn)
    finally:
        conn.close()
