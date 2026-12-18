"""The renders table: revisions, supersede, and the last good render."""

import json
import sqlite3
import threading

import pytest


def _job(function: str = "matrix2map") -> str:
    from app import db, jobs

    db.init_db()
    return jobs.create_job("session-one", function, {"csv_path": "uploads/a.csv"})


def _statuses(job_id: str) -> list[tuple[int, str]]:
    from app import config

    conn = sqlite3.connect(config.DB_PATH)
    try:
        return list(
            conn.execute(
                "SELECT revision, status FROM renders WHERE job_id = ? ORDER BY revision",
                (job_id,),
            )
        )
    finally:
        conn.close()


def test_revisions_start_at_one_and_increase():
    from app.renders import request_render

    job_id = _job()
    assert request_render(job_id, {"vmax": 1}) == 1
    assert request_render(job_id, {"vmax": 2}) == 2


def test_a_new_request_supersedes_older_queued_renders():
    from app.renders import STATUS_QUEUED, STATUS_SUPERSEDED, request_render

    job_id = _job()
    request_render(job_id, {"vmax": 1})
    request_render(job_id, {"vmax": 2})
    assert _statuses(job_id) == [(1, STATUS_SUPERSEDED), (2, STATUS_QUEUED)]


def test_a_running_render_is_not_superseded():
    from app import config
    from app.renders import STATUS_QUEUED, STATUS_RUNNING, request_render

    job_id = _job()
    request_render(job_id, {"vmax": 1})
    conn = sqlite3.connect(config.DB_PATH)
    try:
        conn.execute(
            "UPDATE renders SET status = ? WHERE job_id = ? AND revision = 1",
            (STATUS_RUNNING, job_id),
        )
        conn.commit()
    finally:
        conn.close()
    assert request_render(job_id, {"vmax": 2}) == 2
    assert _statuses(job_id) == [(1, STATUS_RUNNING), (2, STATUS_QUEUED)]


def test_request_render_rejects_an_unknown_job():
    from app import db
    from app.renders import request_render

    db.init_db()
    for job_id in (None, "", 5, "missing-job"):
        with pytest.raises(ValueError, match="Job was not found."):
            request_render(job_id, {"vmax": 1})
    from app import config

    conn = sqlite3.connect(config.DB_PATH)
    try:
        count = conn.execute("SELECT COUNT(*) FROM renders").fetchone()[0]
    finally:
        conn.close()
    assert count == 0


def test_request_render_does_not_require_a_finished_map_or_shift():
    from app.renders import request_render

    job_id = _job("preprocess")
    assert request_render(job_id, {"stride": 1}) == 1


def test_concurrent_request_render_calls_produce_unique_revisions():
    from app.renders import request_render

    job_id = _job()
    found = []
    errors = []

    def run():
        try:
            found.append(request_render(job_id, {"vmax": 1}))
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert sorted(found) == [1, 2]
    assert [status for _rev, status in _statuses(job_id)] == ["superseded", "queued"]


def test_latest_render_is_the_highest_revision():
    from app.renders import request_render, latest_render

    job_id = _job()
    request_render(job_id, {"vmax": 1})
    request_render(job_id, {"vmax": 2})
    row = latest_render(job_id)
    assert row["revision"] == 2
    assert row["status"] == "queued"
    assert row["params"] == {"vmax": 2}
    assert row["job_id"] == job_id


def test_last_good_render_is_none_until_render_json_is_set():
    from app import config, jobs
    from app.renders import last_good_render

    job_id = _job()
    assert last_good_render(job_id) is None
    stored = {"revision": 1, "params": {"vmax": 3}, "outputs": ["map.png"]}
    conn = sqlite3.connect(config.DB_PATH)
    try:
        conn.execute(
            "UPDATE jobs SET render_json = ? WHERE id = ?",
            (json.dumps(stored), job_id),
        )
        conn.commit()
    finally:
        conn.close()
    assert last_good_render(job_id) == stored
    assert jobs.get_job(job_id)["render_json"] == json.dumps(stored)
