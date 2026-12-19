"""Schema version. Migrations only add to the version-0 tables."""

import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import pytest

from app.db import SCHEMA, init_db


def _point_at(monkeypatch, tmp_path):
    """The database path the autouse fixture already pointed at this test."""
    from app import config

    return config.DB_PATH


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


def test_a_fresh_database_ends_at_user_version_4(monkeypatch, tmp_path):
    path = _point_at(monkeypatch, tmp_path)
    init_db()
    assert _user_version(path) == 4
    assert {"token", "expires_at", "parent_job_id", "error_code", "render_json", "is_sample"} <= _column_names(
        path, "jobs"
    )
    assert {"token_hash", "expired_at", "deleted_at"} <= _column_names(path, "tombstones")
    assert {"id", "example_key", "preview_id"} <= _column_names(path, "renders")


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
    assert _user_version(path) == 4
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
    assert _user_version(path) == 4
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


def test_a_version_1_database_gains_renders_and_keeps_every_row(monkeypatch, tmp_path):
    path = _point_at(monkeypatch, tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.executescript(SCHEMA)
        conn.execute("PRAGMA user_version = 1")
        conn.execute("ALTER TABLE jobs ADD COLUMN token TEXT")
        conn.execute("ALTER TABLE jobs ADD COLUMN expires_at TEXT")
        conn.execute("ALTER TABLE jobs ADD COLUMN parent_job_id TEXT")
        conn.execute("ALTER TABLE jobs ADD COLUMN error_code TEXT")
        conn.execute(
            "INSERT INTO jobs (id, session_id, function, params_json, status, created_at, "
            "token, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "job-kept",
                "session-one",
                "matrix2map",
                '{"title": "kept"}',
                "finished",
                "2026-01-02T03:04:05+00:00",
                "t" * 43,
                "2026-01-09T03:04:05+00:00",
            ),
        )
        conn.commit()
    finally:
        conn.close()
    init_db()
    assert _user_version(path) == 4
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT id, params_json, render_json, is_sample FROM jobs").fetchone()
        render_count = conn.execute("SELECT COUNT(*) FROM renders").fetchone()[0]
    finally:
        conn.close()
    assert row["id"] == "job-kept"
    assert row["params_json"] == '{"title": "kept"}'
    assert row["render_json"] is None
    assert row["is_sample"] == 0
    assert render_count == 0
    init_db()
    assert _user_version(path) == 4


def test_a_version_2_database_gains_is_sample_default_zero(monkeypatch, tmp_path):
    from app import db

    path = _point_at(monkeypatch, tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.executescript(SCHEMA)
        db.migration_1(conn)
        db.migration_2(conn)
        conn.execute("PRAGMA user_version = 2")
        conn.execute(
            "INSERT INTO jobs (id, session_id, function, params_json, status, created_at, "
            "token, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "job-v2",
                "session-one",
                "matrix2map",
                '{"title": "kept"}',
                "finished",
                "2026-01-02T03:04:05+00:00",
                "t" * 43,
                "2026-01-09T03:04:05+00:00",
            ),
        )
        conn.commit()
    finally:
        conn.close()
    init_db()
    assert _user_version(path) == 4
    conn = sqlite3.connect(path)
    try:
        value = conn.execute("SELECT is_sample FROM jobs WHERE id = 'job-v2'").fetchone()[0]
    finally:
        conn.close()
    assert value == 0


def test_a_new_job_stores_is_sample_zero_by_default(monkeypatch, tmp_path):
    from app import jobs

    init_db()
    job_id = jobs.create_job("session-one", "matrix2map", {"csv_path": "uploads/a.csv"})
    assert jobs.get_job(job_id)["is_sample"] == 0
    sample_id = jobs.create_job(
        "session-one", "matrix2map", {"csv_path": "uploads/a.csv"}, is_sample=True
    )
    assert jobs.get_job(sample_id)["is_sample"] == 1


def test_deleting_a_job_deletes_its_renders(monkeypatch, tmp_path):
    from app import jobs
    from app.retention import _drop_row

    path = _point_at(monkeypatch, tmp_path)
    init_db()
    job_id = jobs.create_job("session-one", "matrix2map", {"csv_path": "uploads/a.csv"})
    job = jobs.get_job(job_id)
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute(
            "INSERT INTO renders (job_id, revision, params_json, status, created_at) "
            "VALUES (?, 1, '{}', 'queued', '2026-01-02T03:04:05+00:00')",
            (job_id,),
        )
        conn.commit()
    finally:
        conn.close()
    assert _drop_row(job)
    conn = sqlite3.connect(path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        left = conn.execute("SELECT COUNT(*) FROM renders").fetchone()[0]
        job_left = conn.execute("SELECT COUNT(*) FROM jobs WHERE id = ?", (job_id,)).fetchone()[0]
    finally:
        conn.close()
    assert job_left == 0
    assert left == 0


def _index_sql(path, name: str) -> str | None:
    conn = sqlite3.connect(path)
    try:
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = ?",
            (name,),
        ).fetchone()
    finally:
        conn.close()
    return None if row is None else row[0]


def test_a_version_3_database_gains_preview_columns(monkeypatch, tmp_path):
    from app import db

    path = _point_at(monkeypatch, tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.executescript(SCHEMA)
        db.migration_1(conn)
        db.migration_2(conn)
        db.migration_3(conn)
        conn.execute("PRAGMA user_version = 3")
        conn.execute(
            "INSERT INTO jobs (id, session_id, function, params_json, status, created_at, "
            "token, expires_at, is_sample) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "job-v3",
                "session-one",
                "matrix2map",
                '{"title": "kept"}',
                "finished",
                "2026-01-02T03:04:05+00:00",
                "t" * 43,
                "2026-01-09T03:04:05+00:00",
                0,
            ),
        )
        conn.execute(
            "INSERT INTO renders (job_id, revision, params_json, status, created_at) "
            "VALUES (?, 1, '{}', 'finished', '2026-01-02T03:04:05+00:00')",
            ("job-v3",),
        )
        conn.commit()
    finally:
        conn.close()
    init_db()
    assert _user_version(path) == 4
    assert {"example_key", "preview_id"} <= _column_names(path, "renders")
    index_sql = _index_sql(path, "idx_renders_preview_revision")
    assert index_sql is not None
    assert "example_key" in index_sql
    assert "preview_id" in index_sql
    assert "revision" in index_sql
    assert "job_id IS NULL" in index_sql
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT job_id, revision, example_key, preview_id FROM renders"
        ).fetchone()
        kept = conn.execute(
            "SELECT params_json, is_sample FROM jobs WHERE id = 'job-v3'"
        ).fetchone()
    finally:
        conn.close()
    assert row["job_id"] == "job-v3"
    assert row["revision"] == 1
    assert row["example_key"] is None
    assert row["preview_id"] is None
    assert kept["params_json"] == '{"title": "kept"}'
    assert kept["is_sample"] == 0


def test_the_preview_revision_index_rejects_a_duplicate(monkeypatch, tmp_path):
    path = _point_at(monkeypatch, tmp_path)
    init_db()
    conn = sqlite3.connect(path)
    try:
        conn.execute(
            "INSERT INTO renders (job_id, revision, params_json, status, created_at, "
            "example_key, preview_id) VALUES (NULL, 1, '{}', 'queued', "
            "'2026-01-02T03:04:05+00:00', 'map', 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')"
        )
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO renders (job_id, revision, params_json, status, created_at, "
                "example_key, preview_id) VALUES (NULL, 1, '{}', 'queued', "
                "'2026-01-02T03:04:06+00:00', 'map', 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')"
            )
            conn.commit()
        conn.rollback()
        conn.execute(
            "INSERT INTO renders (job_id, revision, params_json, status, created_at, "
            "example_key, preview_id) VALUES (NULL, 1, '{}', 'queued', "
            "'2026-01-02T03:04:07+00:00', 'shift', 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')"
        )
        conn.execute(
            "INSERT INTO renders (job_id, revision, params_json, status, created_at) "
            "VALUES (NULL, 1, '{}', 'queued', '2026-01-02T03:04:08+00:00')"
        )
        conn.commit()
        count = conn.execute("SELECT COUNT(*) FROM renders").fetchone()[0]
    finally:
        conn.close()
    assert count == 3
