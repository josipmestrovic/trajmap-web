"""Schema version. Migrations only add to the version-0 tables."""

import sqlite3

import pytest

from app.db import SCHEMA, init_db


def _point_at(monkeypatch, tmp_path):
    from app import config

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SESSIONS_DIR", data / "sessions")
    monkeypatch.setattr(config, "DB_PATH", data / "trajmap.db")
    return data / "trajmap.db"


def _user_version(path) -> int:
    conn = sqlite3.connect(path)
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def test_a_fresh_database_stays_at_version_zero_until_a_migration_exists(monkeypatch, tmp_path):
    from app import db

    monkeypatch.setattr(db, "MIGRATIONS", [])
    path = _point_at(monkeypatch, tmp_path)
    init_db()
    assert _user_version(path) == 0


def test_a_newer_database_is_left_alone(monkeypatch, tmp_path):
    path = _point_at(monkeypatch, tmp_path)
    path.parent.mkdir(parents=True)
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    conn.execute("PRAGMA user_version = 5")
    conn.commit()
    conn.close()
    init_db()
    assert _user_version(path) == 5


def _column_names(path, table: str) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    finally:
        conn.close()


def test_a_fresh_database_ends_at_user_version_1(monkeypatch, tmp_path):
    path = _point_at(monkeypatch, tmp_path)
    init_db()
    assert _user_version(path) == 1
    assert {"token", "expires_at", "parent_job_id", "error_code"} <= _column_names(path, "jobs")
    assert {"token_hash", "expired_at", "deleted_at"} <= _column_names(path, "tombstones")


def test_a_failing_migration_rolls_back(monkeypatch, tmp_path):
    from app import db

    path = _point_at(monkeypatch, tmp_path)

    def boom(conn):
        conn.execute("ALTER TABLE jobs ADD COLUMN boom TEXT")
        raise RuntimeError("stop")

    monkeypatch.setattr(db, "MIGRATIONS", [boom])
    with pytest.raises(RuntimeError, match="stop"):
        init_db()
    assert _user_version(path) == 0
    conn = sqlite3.connect(path)
    try:
        names = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
    finally:
        conn.close()
    assert "boom" not in names
