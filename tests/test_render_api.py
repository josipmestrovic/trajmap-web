"""Render request and latest-render routes. No render child runs here."""

import json
import sqlite3

_TINY = "0,1,2,3\n0.1,0.2,0.3,0.4\n0.2,0.1,0.4,0.3\n"


def _client():
    from app import create_app, db

    db.init_db()
    app = create_app()
    return app, app.test_client()


def _finished(function: str = "matrix2map", params: dict | None = None):
    from app import config, jobs

    session_id = "ab" * 16
    folder = config.SESSIONS_DIR / session_id / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "map.csv").write_text(_TINY, encoding="utf-8")
    body = {"csv_path": "uploads/map.csv", "title": "Map"}
    if function == "shift":
        body = {
            "csv_path": "uploads/map.csv",
            "res1": 1,
            "res2": 2,
            "time1": 2,
            "time2": 4,
            "label": "region",
        }
    if params:
        body.update(params)
    job_id = jobs.create_job(session_id, function, body)
    jobs.claim_next_job()
    jobs.mark_finished(job_id, ["map.png"] if function == "matrix2map" else ["shift.csv", "graph.png"], {})
    return jobs.get_job(job_id)


def _stored_params(job_id: str) -> dict:
    from app import config

    conn = sqlite3.connect(config.DB_PATH)
    try:
        raw = conn.execute(
            "SELECT params_json FROM renders WHERE job_id = ? ORDER BY revision DESC LIMIT 1",
            (job_id,),
        ).fetchone()[0]
    finally:
        conn.close()
    return json.loads(raw)


def test_a_render_request_returns_the_revision_and_sets_no_cookie():
    _app, client = _client()
    job = _finished()
    response = client.post(
        f"/api/jobs/{job['token']}/renders",
        json={"params": {"title": "Again", "vmin": 0, "vmax": 7, "cmap": 0}},
    )
    assert response.status_code == 202
    assert response.get_json() == {"revision": 1, "status": "queued"}
    assert response.headers.getlist("Set-Cookie") == []
    assert response.headers["X-Robots-Tag"] == "noindex, nofollow"


def test_a_second_request_supersedes_the_queued_render():
    from app.renders import latest_render

    _app, client = _client()
    job = _finished()
    client.post(f"/api/jobs/{job['token']}/renders", json={"params": {"title": "One"}})
    second = client.post(f"/api/jobs/{job['token']}/renders", json={"params": {"title": "Two"}})
    assert second.status_code == 202
    assert second.get_json()["revision"] == 2
    assert latest_render(job["id"])["params"] == {"title": "Two"}


def test_invalid_render_params_are_422_and_store_nothing():
    from app.renders import latest_render

    _app, client = _client()
    job = _finished()
    response = client.post(
        f"/api/jobs/{job['token']}/renders",
        json={"params": {"cmap": 99}},
    )
    assert response.status_code == 422
    body = response.get_json()
    assert body["fields"]["cmap"] == "cmap must be a whole number from 0 to 4."
    assert latest_render(job["id"]) is None


def test_unknown_expired_and_unfinished_jobs_are_404():
    from app import config, jobs

    _app, client = _client()
    missing = client.post(
        "/api/jobs/" + ("A" * 43) + "/renders",
        json={"params": {"title": "No"}},
    )
    assert missing.status_code == 404
    job = _finished()
    conn = sqlite3.connect(config.DB_PATH)
    try:
        conn.execute(
            "UPDATE jobs SET expires_at = ? WHERE id = ?",
            ("2000-01-01T00:00:00+00:00", job["id"]),
        )
        conn.commit()
    finally:
        conn.close()
    expired = client.get(f"/api/jobs/{job['token']}/renders/latest")
    assert expired.status_code == 404
    queued_id = jobs.create_job("ab" * 16, "matrix2map", {"csv_path": "uploads/map.csv"})
    token = jobs.get_job(queued_id)["token"]
    unfinished = client.post(
        f"/api/jobs/{token}/renders",
        json={"params": {"title": "Soon"}},
    )
    assert unfinished.status_code == 404


def test_a_finished_difference_job_cannot_be_rendered():
    from app import jobs

    _app, client = _client()
    job_id = jobs.create_job("ab" * 16, "matrix_subtract", {})
    jobs.claim_next_job()
    jobs.mark_finished(job_id, ["difference.csv"], {})
    token = jobs.get_job(job_id)["token"]
    response = client.post(f"/api/jobs/{token}/renders", json={"params": {"title": "No"}})
    assert response.status_code == 400
    assert response.get_json()["error"] == "This job does not support rendering."
    bad = client.post(f"/api/jobs/{token}/renders", json=["no"])
    assert bad.status_code == 400


def test_a_missing_matrix_is_409():
    from app import config

    _app, client = _client()
    job = _finished()
    (config.SESSIONS_DIR / job["session_id"] / "uploads" / "map.csv").unlink()
    response = client.post(
        f"/api/jobs/{job['token']}/renders",
        json={"params": {"title": "Gone"}},
    )
    assert response.status_code == 409
    assert response.get_json()["error"] == "The matrix for this job is no longer available."


def test_path_keys_and_dpi_are_not_stored():
    _app, client = _client()
    job = _finished()
    response = client.post(
        f"/api/jobs/{job['token']}/renders",
        json={"params": {
            "title": "Safe",
            "csv_path": "uploads/other.csv",
            "dpi": 10000,
            "unknown": 1,
        }},
    )
    assert response.status_code == 202
    assert _stored_params(job["id"]) == {"title": "Safe"}


def test_a_null_tick_is_stored_and_accepted():
    _app, client = _client()
    job = _finished(params={"x_major": 5})
    response = client.post(
        f"/api/jobs/{job['token']}/renders",
        json={"params": {"x_major": None, "title": "Auto"}},
    )
    assert response.status_code == 202
    assert _stored_params(job["id"])["x_major"] is None


def test_a_full_render_queue_is_503_but_the_same_job_can_replace_its_request(monkeypatch):
    from app import config, jobs

    monkeypatch.setattr(config, "MAX_QUEUED_RENDERS", 1)
    _app, client = _client()
    first = _finished()
    assert client.post(
        f"/api/jobs/{first['token']}/renders",
        json={"params": {"title": "One"}},
    ).status_code == 202
    second_id = jobs.create_job(
        first["session_id"], "matrix2map", {"csv_path": "uploads/map.csv", "title": "Other"}
    )
    jobs.claim_next_job()
    jobs.mark_finished(second_id, ["map.png"], {})
    second = jobs.get_job(second_id)
    full = client.post(
        f"/api/jobs/{second['token']}/renders",
        json={"params": {"title": "Two"}},
    )
    assert full.status_code == 503
    assert full.get_json()["error"] == "The render queue is full. Please try again later."
    again = client.post(
        f"/api/jobs/{first['token']}/renders",
        json={"params": {"title": "Again"}},
    )
    assert again.status_code == 202


def test_render_requests_over_the_rate_are_429(monkeypatch):
    from app import config

    monkeypatch.setattr(config, "RENDER_RATE_MAX", 1)
    _app, client = _client()
    job = _finished()
    assert client.post(
        f"/api/jobs/{job['token']}/renders",
        json={"params": {"title": "One"}},
    ).status_code == 202
    blocked = client.post(
        f"/api/jobs/{job['token']}/renders",
        json={"params": {"title": "Two"}},
    )
    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"]
    assert "too quickly" in blocked.get_json()["error"]


def test_latest_shows_a_queued_render_and_sets_no_cookie():
    _app, client = _client()
    job = _finished()
    empty = client.get(f"/api/jobs/{job['token']}/renders/latest")
    assert empty.status_code == 200
    assert empty.get_json() == {"latest": None, "last_good": None}
    assert empty.headers.getlist("Set-Cookie") == []
    client.post(f"/api/jobs/{job['token']}/renders", json={"params": {"title": "Queued"}})
    latest = client.get(f"/api/jobs/{job['token']}/renders/latest").get_json()
    assert latest["latest"]["revision"] == 1
    assert latest["latest"]["status"] == "queued"
    assert latest["latest"]["params"] == {"title": "Queued"}
    assert latest["last_good"] is None
