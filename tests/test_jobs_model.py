"""Job tokens and the status vocabulary. Routes and the worker stay unchanged."""

import uuid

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
