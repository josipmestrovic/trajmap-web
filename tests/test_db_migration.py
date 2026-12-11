"""Schema version. Migrations only add to the version-0 tables."""

import sqlite3
import threading
from datetime import datetime, timedelta, timezone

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


def _insert_old(path, job_id: str, status: str, created_at: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.executescript(SCHEMA)
        conn.execute(
            "INSERT INTO jobs (id, session_id, function, params_json, status, created_at, "
            "started_at, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (job_id, "session-one", "matrix2map", '{"title": "kept"}', status, created_at,
             "2026-01-02T03:04:05+00:00", "2026-01-02T04:00:00+00:00"),
        )
        conn.commit()
    finally:
        conn.close()


def _rows(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return list(conn.execute(
            "SELECT id, session_id, function, params_json, status, created_at, "
            "started_at, finished_at, token, expires_at FROM jobs ORDER BY id"
        ))
    finally:
        conn.close()


def test_an_old_database_gains_tokens_without_changing_rows(monkeypatch, tmp_path):
    from app import config

    monkeypatch.setattr(config, "SESSION_RETENTION_DAYS", 7)
    path = _point_at(monkeypatch, tmp_path)
    created = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)
    created_text = created.isoformat()
    _insert_old(path, "job-queued", "queued", created_text)
    _insert_old(path, "job-finished", "finished", created_text)
    init_db()
    assert _user_version(path) == 1
    rows = _rows(path)
    assert [row["id"] for row in rows] == ["job-finished", "job-queued"]
    tokens = [row["token"] for row in rows]
    assert len(set(tokens)) == 2
    expected = (created + timedelta(days=7)).isoformat()
    for row in rows:
        assert len(row["token"]) == 43
        assert row["expires_at"] == expected
        assert row["session_id"] == "session-one"
        assert row["function"] == "matrix2map"
        assert row["params_json"] == '{"title": "kept"}'
        assert row["created_at"] == created_text
        assert row["started_at"] == "2026-01-02T03:04:05+00:00"
        assert row["finished_at"] == "2026-01-02T04:00:00+00:00"
    assert rows[0]["status"] == "finished"
    assert rows[1]["status"] == "queued"
    init_db()
    again = _rows(path)
    assert [row["token"] for row in again] == tokens


def test_two_threads_migrate_an_old_database_once(monkeypatch, tmp_path):
    path = _point_at(monkeypatch, tmp_path)
    created = datetime(2026, 1, 2, tzinfo=timezone.utc).isoformat()
    _insert_old(path, "job-one", "queued", created)
    errors = []

    def run():
        try:
            init_db()
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert _user_version(path) == 1
    tokens = [row["token"] for row in _rows(path)]
    assert len(tokens) == 1
    assert len(tokens[0]) == 43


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
