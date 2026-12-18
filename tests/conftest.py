"""Test setup that must run before the app is imported.

The server refuses to start without TRAJMAP_SECRET_KEY. Tests set a stand-in
here so create_app stays free of any pytest check. This value is not a
server secret.

create_app() opens the database. Every test gets its own data directory so
a forgotten redirect cannot migrate the real data/trajmap.db.
"""

import os

import pytest

# A server start rejects a key shorter than 32 characters. Replace a missing
# or too-short value so a leftover from an older check does not fail the suite.
_TEST_SECRET_KEY = "test-only-secret-key-not-for-the-server"
if len(os.environ.get("TRAJMAP_SECRET_KEY", "").strip()) < 32:
    os.environ["TRAJMAP_SECRET_KEY"] = _TEST_SECRET_KEY


@pytest.fixture(autouse=True)
def _keep_tests_off_the_repo_data_directory(monkeypatch, tmp_path):
    """Point data paths at this test's temp folder before the test runs."""
    from app import config

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SESSIONS_DIR", data / "sessions")
    monkeypatch.setattr(config, "DB_PATH", data / "trajmap.db")


@pytest.fixture(autouse=True)
def _lookup_limit_stays_out_of_ordinary_tests(monkeypatch):
    """Keep a shared test address from tripping the lookup limit.

    A fresh client and a warmed client use one app and 127.0.0.1, so their
    404s add up. Rate-limit tests set LOOKUP_FAILURE_MAX themselves. The
    default of 20 is proved by reloading config from the environment.
    """
    from app import config

    monkeypatch.setattr(config, "LOOKUP_FAILURE_MAX", 1_000_000)


@pytest.fixture(autouse=True)
def _disk_watcher_sees_plenty_of_free_space(monkeypatch):
    """Keep the running-job disk check from seeing this machine's free space.

    Admission tests patch admission.free_disk_bytes themselves. This fixture
    patches only the function the job watcher calls.
    """
    from app import limits_watch

    monkeypatch.setattr(limits_watch, "free_disk_bytes", lambda: 2**62)
