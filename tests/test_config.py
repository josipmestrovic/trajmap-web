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

    monkeypatch.setenv("TRAJMAP_SECRET_KEY", "too-short")
    with pytest.raises(RuntimeError, match="TRAJMAP_SECRET_KEY") as short:
        require_secret_key(dev=False)
    assert "too-short" not in str(short.value)

    monkeypatch.setenv("TRAJMAP_SECRET_KEY", "a" * 32)
    assert require_secret_key(dev=False) == "a" * 32


def test_the_env_example_lists_every_setting():
    import re
    from pathlib import Path

    names = set()
    for path in Path("app").rglob("*.py"):
        names.update(re.findall(r"TRAJMAP_[A-Z0-9_]+", path.read_text(encoding="utf-8")))
    names.add("TMPDIR")
    example = Path("deploy/trajmap.env.example").read_text(encoding="utf-8")
    assigned = set()
    for line in example.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        assigned.add(stripped.split("=", 1)[0].strip())
    missing = sorted(name for name in names if name not in assigned)
    assert missing == []
    assert "193.198" not in example


def test_the_bundled_sample_is_in_the_checkout():
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "app" / "sample_data" / "protein_matrix.csv"
    assert path.is_file()
    assert path.parent.name == "sample_data"
    assert path.stat().st_size > 0


def test_debug_mode_may_use_the_public_fallback(monkeypatch):
    monkeypatch.delenv("TRAJMAP_SECRET_KEY", raising=False)
    assert require_secret_key(dev=True) == DEV_SECRET_KEY


@pytest.mark.parametrize("raw, expected", [
    (None, True),
    ("true", True),
    ("YES", True),
    ("1", True),
    ("false", False),
    ("No", False),
    ("0", False),
])
def test_cookie_secure_accepts_only_strict_booleans(monkeypatch, raw, expected):
    from app.config import env_flag

    if raw is None:
        monkeypatch.delenv("TRAJMAP_COOKIE_SECURE", raising=False)
    else:
        monkeypatch.setenv("TRAJMAP_COOKIE_SECURE", raw)
    assert env_flag("TRAJMAP_COOKIE_SECURE", True) is expected


def test_existing_integer_settings_keep_their_defaults(monkeypatch):
    import importlib

    from app import config

    for name in (
        "TRAJMAP_RETENTION_DAYS",
        "TRAJMAP_JOB_TIMEOUT",
        "TRAJMAP_PREPROCESS_TIMEOUT",
        "TRAJMAP_JOB_KILL_GRACE_SECONDS",
        "TRAJMAP_CLEANUP_INTERVAL_MINUTES",
    ):
        monkeypatch.delenv(name, raising=False)
    importlib.reload(config)
    assert config.SESSION_RETENTION_DAYS == 7
    assert config.JOB_TIMEOUT_SECONDS == 30 * 60
    assert config.PREPROCESS_TIMEOUT_SECONDS == 2 * 60 * 60
    assert config.JOB_KILL_GRACE_SECONDS == 5
    assert config.CLEANUP_INTERVAL_MINUTES == 60


def test_placeholder_limits_keep_their_defaults(monkeypatch):
    import importlib

    from app import config

    for name in (
        "TRAJMAP_MAX_FILE_MIB",
        "TRAJMAP_MAX_JOB_INPUT_MIB",
        "TRAJMAP_MAX_FILES_PER_JOB",
        "TRAJMAP_MAX_AVERAGE_MATRICES",
        "TRAJMAP_MAX_TICKS",
        "TRAJMAP_MAX_CONCURRENT_UPLOADS",
        "TRAJMAP_MAX_CONCURRENT_UPLOADS_GLOBAL",
        "TRAJMAP_UPLOAD_RATE_MAX",
        "TRAJMAP_UPLOAD_RATE_WINDOW_SECONDS",
        "TRAJMAP_MAX_QUEUED_JOBS",
        "TRAJMAP_SUBMIT_RATE_MAX",
        "TRAJMAP_SUBMIT_RATE_WINDOW_SECONDS",
        "TRAJMAP_MAX_TOTAL_DATA_GIB",
        "TRAJMAP_MIN_FREE_DISK_GIB",
        "TRAJMAP_CSV_INSPECT_MAX_MIB",
        "TRAJMAP_MAX_JOB_WORKSPACE_MIB",
        "TRAJMAP_JOB_MEMORY_LIMIT_MIB",
    ):
        monkeypatch.delenv(name, raising=False)
    importlib.reload(config)
    assert config.MAX_FILE_MIB == 2048
    assert config.MAX_JOB_INPUT_MIB == 4096
    assert config.MAX_FILES_PER_JOB == 20
    assert config.MAX_AVERAGE_MATRICES == 8
    assert config.MAX_TICKS == 100
    assert config.MAX_CONCURRENT_UPLOADS == 2
    assert config.MAX_CONCURRENT_UPLOADS_GLOBAL == 4
    assert config.UPLOAD_RATE_MAX == 30
    assert config.UPLOAD_RATE_WINDOW_SECONDS == 60
    assert config.MAX_QUEUED_JOBS == 20
    assert config.SUBMIT_RATE_MAX == 10
    assert config.SUBMIT_RATE_WINDOW_SECONDS == 60
    assert config.MAX_TOTAL_DATA_GIB == 50
    assert config.MIN_FREE_DISK_GIB == 2
    assert config.CSV_INSPECT_MAX_MIB == 200
    assert config.MAX_JOB_WORKSPACE_MIB == 8192
    assert config.JOB_MEMORY_LIMIT_MIB == 8192
    assert config.content_length_bytes() == (2048 + 1) * 1024 * 1024


def test_sample_preview_ttl_defaults_to_twenty_four_hours(monkeypatch):
    import importlib

    from app import config

    monkeypatch.delenv("TRAJMAP_SAMPLE_PREVIEW_TTL_HOURS", raising=False)
    importlib.reload(config)
    assert config.SAMPLE_PREVIEW_TTL_HOURS == 24


def test_a_bad_sample_preview_ttl_is_a_startup_error(monkeypatch):
    import importlib

    from app import config

    try:
        for raw in ("", "   ", "nope", "0", "1.5"):
            monkeypatch.setenv("TRAJMAP_SAMPLE_PREVIEW_TTL_HOURS", raw)
            with pytest.raises(RuntimeError, match="TRAJMAP_SAMPLE_PREVIEW_TTL_HOURS") as caught:
                importlib.reload(config)
            message = str(caught.value)
            assert "at least 1" in message
            rejected = raw.strip()
            if rejected:
                assert rejected not in message
    finally:
        monkeypatch.delenv("TRAJMAP_SAMPLE_PREVIEW_TTL_HOURS", raising=False)
        importlib.reload(config)


def test_ensure_directories_creates_the_preview_folder(monkeypatch, tmp_path):
    from app import config

    data = tmp_path / "preview-data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SESSIONS_DIR", data / "sessions")
    config.ensure_directories()
    assert (data / "sample-previews").is_dir()


def test_lookup_limit_defaults_are_twenty_and_six_hundred(monkeypatch):
    import importlib

    from app import config

    monkeypatch.delenv("TRAJMAP_LOOKUP_FAILURE_MAX", raising=False)
    monkeypatch.delenv("TRAJMAP_LOOKUP_WINDOW_SECONDS", raising=False)
    importlib.reload(config)
    assert config.LOOKUP_FAILURE_MAX == 20
    assert config.LOOKUP_WINDOW_SECONDS == 600


def test_a_bad_lookup_limit_is_a_startup_error(monkeypatch):
    import importlib

    from app import config

    try:
        for raw in ("nope", "0"):
            monkeypatch.setenv("TRAJMAP_LOOKUP_FAILURE_MAX", raw)
            with pytest.raises(RuntimeError, match="TRAJMAP_LOOKUP_FAILURE_MAX") as caught:
                importlib.reload(config)
            message = str(caught.value)
            assert "at least 1" in message
            assert raw not in message
    finally:
        monkeypatch.delenv("TRAJMAP_LOOKUP_FAILURE_MAX", raising=False)
        importlib.reload(config)


def test_env_int_uses_the_default_only_when_unset(monkeypatch):
    from app.config import env_int

    monkeypatch.delenv("TRAJMAP_EXAMPLE_LIMIT", raising=False)
    assert env_int("TRAJMAP_EXAMPLE_LIMIT", 7, minimum=1) == 7


@pytest.mark.parametrize("raw", ["", "   ", "abc", "1.5", "1.0", "²", "١٢", "0", "11"])
def test_env_int_rejects_blank_text_float_and_out_of_range(monkeypatch, raw):
    from app.config import env_int

    monkeypatch.setenv("TRAJMAP_EXAMPLE_LIMIT", raw)
    monkeypatch.setenv("TRAJMAP_OTHER_LIMIT", "secret-neighbour")
    with pytest.raises(RuntimeError, match="TRAJMAP_EXAMPLE_LIMIT") as caught:
        env_int("TRAJMAP_EXAMPLE_LIMIT", 7, minimum=1, maximum=10)
    message = str(caught.value)
    assert "from 1 to 10" in message
    assert "secret-neighbour" not in message
    rejected = raw.strip()
    if rejected and not rejected.isdigit():
        assert rejected not in message


def test_cookie_secure_rejects_an_unknown_word(monkeypatch):
    from app.config import env_flag

    monkeypatch.setenv("TRAJMAP_COOKIE_SECURE", "maybe")
    with pytest.raises(RuntimeError, match="TRAJMAP_COOKIE_SECURE"):
        env_flag("TRAJMAP_COOKIE_SECURE", True)

    monkeypatch.setenv("TRAJMAP_COOKIE_SECURE", "  ")
    with pytest.raises(RuntimeError, match="TRAJMAP_COOKIE_SECURE"):
        env_flag("TRAJMAP_COOKIE_SECURE", True)


def test_create_app_rejects_a_file_limit_above_the_job_limit(monkeypatch):
    from app import config, create_app

    monkeypatch.setattr(config, "MAX_FILE_MIB", 5000)
    monkeypatch.setattr(config, "MAX_JOB_INPUT_MIB", 100)
    with pytest.raises(RuntimeError, match="TRAJMAP_MAX_FILE_MIB") as caught:
        create_app()
    assert "TRAJMAP_MAX_JOB_INPUT_MIB" in str(caught.value)


def test_the_worker_refuses_a_contradiction_before_the_database(monkeypatch):
    from app import config, worker

    monkeypatch.setattr(config, "MAX_FILE_MIB", 5000)
    monkeypatch.setattr(config, "MAX_JOB_INPUT_MIB", 100)

    def must_not_open(*_args, **_kwargs):
        raise AssertionError("database opened")

    monkeypatch.setattr(worker.db, "init_db", must_not_open)
    with pytest.raises(RuntimeError, match="TRAJMAP_MAX_FILE_MIB") as caught:
        worker.run_forever()
    assert "TRAJMAP_MAX_JOB_INPUT_MIB" in str(caught.value)


def test_gunicorn_threads_follow_the_global_upload_cap(monkeypatch):
    import importlib
    import runpy
    from pathlib import Path

    from app import config

    monkeypatch.setenv("TRAJMAP_MAX_CONCURRENT_UPLOADS_GLOBAL", "6")
    try:
        importlib.reload(config)
        loaded = runpy.run_path(str(Path(__file__).resolve().parents[1] / "gunicorn.conf.py"))
        assert loaded["workers"] == 1
        assert loaded["threads"] == config.MAX_CONCURRENT_UPLOADS_GLOBAL + 8
        assert loaded["threads"] == 14
    finally:
        monkeypatch.delenv("TRAJMAP_MAX_CONCURRENT_UPLOADS_GLOBAL", raising=False)
        importlib.reload(config)


def test_the_suite_does_not_use_the_repo_database():
    from pathlib import Path

    from app import config

    repo_data = Path(__file__).resolve().parents[1] / "data"
    assert not config.DB_PATH.resolve().is_relative_to(repo_data.resolve())


def test_create_app_uses_the_cookie_flag(monkeypatch):
    from app import create_app

    monkeypatch.setenv("TRAJMAP_COOKIE_SECURE", "false")
    app = create_app()
    assert app.config["SESSION_COOKIE_SECURE"] is False


def test_pages_are_marked_as_english(monkeypatch, tmp_path):
    from app import create_app

    data = tmp_path / "data"
    from app import config
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SESSIONS_DIR", data / "sessions")
    monkeypatch.setattr(config, "DB_PATH", data / "trajmap.db")
    page = create_app().test_client().get("/").get_data(as_text=True)
    assert 'lang="en"' in page


def test_debug_stays_off_unless_run_py_asks_for_it():
    from app import create_app

    assert create_app().debug is False
    assert create_app(debug=True).debug is True


def test_create_app_starts_when_the_secret_is_set():
    import os

    from app import create_app

    app = create_app()
    assert app.config["SECRET_KEY"] == os.environ["TRAJMAP_SECRET_KEY"]
    assert app.config["SECRET_KEY"] != "dev-only-change-me"
    assert app.debug is False
