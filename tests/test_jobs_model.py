"""Job tokens and the status vocabulary. Routes and the worker stay unchanged."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app import config, db
from app.jobs import (
    ENDED_STATUSES,
    STATUS_EXPIRED,
    STATUS_FAILED,
    STATUS_FINISHED,
    STATUS_INTERRUPTED,
    STATUS_QUEUED,
    STATUS_RESOURCE_LIMIT,
    STATUS_RUNNING,
    STATUS_TIMEOUT,
    TERMINAL_STATUSES,
    create_job,
    add_tombstone,
    effective_status,
    get_job,
    get_job_by_token,
    is_token,
    is_tombstoned,
    mark_ended,
    mark_failed,
    new_token,
    purge_tombstones,
    token_hash,
)


def test_terminal_statuses_include_finished_and_ended_does_not():
    assert TERMINAL_STATUSES == {
        STATUS_FINISHED,
        STATUS_FAILED,
        STATUS_TIMEOUT,
        STATUS_INTERRUPTED,
        STATUS_RESOURCE_LIMIT,
    }
    assert STATUS_QUEUED not in TERMINAL_STATUSES
    assert STATUS_RUNNING not in TERMINAL_STATUSES
    assert STATUS_EXPIRED not in TERMINAL_STATUSES
    assert ENDED_STATUSES == TERMINAL_STATUSES - {STATUS_FINISHED}


def test_new_tokens_are_43_url_safe_characters_and_unique():
    tokens = [new_token() for _ in range(1000)]
    assert len(set(tokens)) == 1000
    for token in tokens:
        assert is_token(token)
        assert all(
            char in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-"
            for char in token
        )


def test_is_token_rejects_junk_and_a_trailing_newline():
    valid = "A" * 43
    assert is_token(valid)
    assert not is_token(None)
    assert not is_token("")
    assert not is_token("abc")
    assert not is_token(uuid.uuid4().hex)
    assert not is_token("A" * 42)
    assert not is_token("A" * 44)
    assert not is_token("+" + "A" * 42)
    assert not is_token("/" + "A" * 42)
    assert not is_token(valid + "\n")
    assert not is_token(123)


def test_create_job_stores_a_token_and_a_default_expiry(monkeypatch):
    monkeypatch.setattr(config, "SESSION_RETENTION_DAYS", 3)
    db.init_db()
    job_id = create_job("a" * 32, "matrix2map", {"csv_path": "uploads/a.csv"})
    assert len(job_id) == 32
    assert all(char in "0123456789abcdef" for char in job_id)
    job = get_job(job_id)
    assert is_token(job["token"])
    created = datetime.fromisoformat(job["created_at"])
    expires = datetime.fromisoformat(job["expires_at"])
    assert expires - created == timedelta(days=3)
    assert job["parent_job_id"] is None
    assert job["status"] == "queued"


def test_create_job_stores_an_explicit_iso_expiry_and_parent():
    db.init_db()
    parent_id = create_job("b" * 32, "preprocess", {})
    parent = get_job(parent_id)
    copied_id = create_job(
        "b" * 32,
        "matrix2map",
        {},
        parent_job_id=parent_id,
        expires_at=parent["expires_at"],
    )
    copied = get_job(copied_id)
    assert copied["expires_at"] == parent["expires_at"]
    assert copied["parent_job_id"] == parent_id
    literal = "2026-01-02T03:04:05+00:00"
    literal_id = create_job("b" * 32, "matrix2map", {}, expires_at=literal)
    assert get_job(literal_id)["expires_at"] == literal


def test_get_job_by_token_hits_misses_and_skips_a_bad_token():
    assert get_job_by_token(None) is None
    assert get_job_by_token("abc") is None
    assert get_job_by_token("A" * 43 + "\n") is None
    db.init_db()
    job_id = create_job("c" * 32, "matrix2map", {})
    token = get_job(job_id)["token"]
    assert get_job_by_token(token)["id"] == job_id
    assert get_job_by_token("B" * 43) is None
    conn = db.get_connection()
    try:
        conn.execute(
            "INSERT INTO jobs (id, session_id, function, params_json, status, created_at) "
            "VALUES (?, ?, ?, ?, 'queued', ?)",
            ("d" * 32, "c" * 32, "matrix2map", "{}", "2026-01-01T00:00:00+00:00"),
        )
        conn.commit()
    finally:
        conn.close()
    assert get_job("d" * 32)["token"] is None
    assert get_job_by_token("C" * 43) is None


def test_effective_status_expires_non_running_jobs_including_finished():
    expires = "2026-12-14T10:00:00+00:00"
    before = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)
    on_expiry = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
    after = datetime(2026, 12, 14, 10, 0, 0, 500000, tzinfo=timezone.utc)
    for status in ("queued", "finished", "failed", "timeout"):
        job = {"status": status, "expires_at": expires}
        assert effective_status(job, now=before) == status
        assert effective_status(job, now=on_expiry) == "expired"
        assert effective_status(job, now=after) == "expired"
    running = {"status": "running", "expires_at": expires}
    assert effective_status(running, now=after) == "running"
    assert effective_status({"status": "finished", "expires_at": None}, now=after) == "finished"
    assert effective_status({"status": "queued"}, now=after) == "queued"
    # Same instant written with explicit zero microseconds. Text order puts
    # the form without a fraction first, so a string compare would miss it.
    same_instant = "2026-12-14T10:00:00.000000+00:00"
    finished = {"status": "finished", "expires_at": same_instant}
    assert effective_status(finished, now=on_expiry) == "expired"
    naive = {"status": "finished", "expires_at": "2026-12-14T10:00:00"}
    assert effective_status(naive, now=before) == "finished"
    assert effective_status(naive, now=on_expiry) == "expired"


def test_mark_ended_persists_and_rejects_other_statuses():
    db.init_db()
    job_id = create_job("e" * 32, "matrix2map", {})
    mark_ended(job_id, "timeout", "Stopped after 30 minutes.", error_code="timeout")
    job = get_job(job_id)
    assert job["status"] == "timeout"
    assert job["error_message"] == "Stopped after 30 minutes."
    assert job["error_code"] == "timeout"
    assert job["finished_at"]
    for bad in ("queued", "running", "finished", "expired", "nope"):
        with pytest.raises(ValueError):
            mark_ended(job_id, bad, "no")
    assert get_job(job_id)["status"] == "timeout"


def test_mark_failed_still_records_a_failure():
    db.init_db()
    job_id = create_job("f" * 32, "matrix2map", {})
    mark_failed(job_id, "The job stopped unexpectedly.")
    job = get_job(job_id)
    assert job["status"] == "failed"
    assert job["error_message"] == "The job stopped unexpectedly."
    assert job["error_code"] is None
    assert job["finished_at"]


def test_tombstones_keep_the_hash_and_purge_by_parsed_time(monkeypatch):
    assert is_tombstoned(None) is False
    assert is_tombstoned("abc") is False
    assert is_tombstoned("A" * 43 + "\n") is False
    db.init_db()
    token = "A" * 43
    monkeypatch.setattr("app.jobs._now", lambda: "2026-12-01T00:00:00+00:00")
    add_tombstone(token, "2026-12-14T00:00:00+00:00")
    add_tombstone(token, "2099-01-01T00:00:00+00:00")
    assert is_tombstoned(token)
    conn = db.get_connection()
    try:
        rows = conn.execute(
            "SELECT token_hash, expired_at, deleted_at FROM tombstones"
        ).fetchall()
    finally:
        conn.close()
    assert len(rows) == 1
    assert rows[0]["token_hash"] == token_hash(token)
    assert rows[0]["expired_at"] == "2026-12-14T00:00:00+00:00"
    assert rows[0]["deleted_at"] == "2026-12-01T00:00:00+00:00"
    assert token not in " ".join(str(value) for value in rows[0])
    other = "B" * 43
    monkeypatch.setattr("app.jobs._now", lambda: "2026-12-10T00:00:00.500000+00:00")
    add_tombstone(other, "2026-12-20T00:00:00+00:00")
    assert purge_tombstones(datetime(2026, 12, 5, tzinfo=timezone.utc)) == 1
    assert is_tombstoned(token) is False
    assert is_tombstoned(other) is True
    same_moment = datetime(2026, 12, 10, 0, 0, 0, 500000, tzinfo=timezone.utc)
    assert purge_tombstones(same_moment) == 0
    assert is_tombstoned(other) is True
