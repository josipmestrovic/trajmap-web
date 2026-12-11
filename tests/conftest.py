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
