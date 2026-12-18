"""The read-only limits view. It does not enforce a limit.

The average cap is enforced when a job is submitted and in the worker.
TRAJMAP_MAX_TICKS is not part of this view.
"""

from app.core.dispatcher import FUNCTION_NAMES
from app.limits import analysis_names, current_limits

EXPECTED_ANALYSES = [
    "matrix2map",
    "matrix_average",
    "matrix_subtract",
    "preprocess",
    "shift",
]


def test_analysis_names_match_the_dispatcher_without_validate_csv():
    assert analysis_names() == sorted(FUNCTION_NAMES - {"validate_csv"})
    assert analysis_names() == EXPECTED_ANALYSES
    assert "validate_csv" not in analysis_names()


def test_current_limits_reports_the_shown_settings():
    limits = current_limits()
    assert set(limits) == {
        "max_file_mib",
        "max_job_input_mib",
        "max_files_per_job",
        "max_average_matrices",
        "retention_days",
        "max_run_minutes",
    }
    runs = limits["max_run_minutes"]
    assert runs["preprocess"] == 120
    for name in EXPECTED_ANALYSES:
        if name != "preprocess":
            assert runs[name] == 30


def test_the_limits_endpoint_returns_json(monkeypatch):
    from app import config, create_app

    monkeypatch.setattr(config, "MAX_FILE_MIB", 100)
    monkeypatch.setattr(config, "CSV_INSPECT_MAX_MIB", 100)
    client = create_app().test_client()
    response = client.get("/api/limits")
    assert response.status_code == 200
    body = response.get_json()
    assert body["max_file_mib"] == 100
    assert list(body["max_run_minutes"]) == EXPECTED_ANALYSES


def test_a_monkeypatched_timeout_shows_up_on_the_next_call(monkeypatch):
    from app import config

    monkeypatch.setattr(config, "PREPROCESS_TIMEOUT_SECONDS", 10)
    monkeypatch.setattr(config, "JOB_TIMEOUT_SECONDS", 61)
    monkeypatch.setattr(config, "MAX_FILE_MIB", 100)
    limits = current_limits()
    assert limits["max_file_mib"] == 100
    assert limits["max_run_minutes"]["preprocess"] == 1
    assert limits["max_run_minutes"]["matrix2map"] == 2
