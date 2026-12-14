"""Job tokens and the status vocabulary. Routes and the worker stay unchanged."""

import uuid
from datetime import datetime, timedelta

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
    get_job,
    is_token,
    new_token,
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
