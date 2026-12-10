"""Startup settings: the secret key and, later, the cookie flag."""

import pytest

from app.config import DEV_SECRET_KEY, require_secret_key


def test_a_server_start_refuses_a_missing_or_public_secret(monkeypatch):
    monkeypatch.delenv("TRAJMAP_SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError, match="TRAJMAP_SECRET_KEY") as missing:
        require_secret_key(dev=False)
    assert DEV_SECRET_KEY not in str(missing.value)
    assert "token_hex" in str(missing.value)

    monkeypatch.setenv("TRAJMAP_SECRET_KEY", "   ")
    with pytest.raises(RuntimeError, match="TRAJMAP_SECRET_KEY"):
        require_secret_key(dev=False)

    monkeypatch.setenv("TRAJMAP_SECRET_KEY", DEV_SECRET_KEY)
    with pytest.raises(RuntimeError, match="TRAJMAP_SECRET_KEY") as pasted:
        require_secret_key(dev=False)
    assert DEV_SECRET_KEY not in str(pasted.value)


def test_debug_mode_may_use_the_public_fallback(monkeypatch):
    monkeypatch.delenv("TRAJMAP_SECRET_KEY", raising=False)
    assert require_secret_key(dev=True) == DEV_SECRET_KEY


def test_create_app_starts_when_the_secret_is_set():
    from app import create_app

    app = create_app()
    assert app.config["SECRET_KEY"] == "test-only-secret-key-not-for-the-server"
    assert app.debug is False
