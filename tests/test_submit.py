"""Submit admission: storage, the queue, and the rate. A duplicate child skips them."""

import sqlite3


def _client():
    from app import create_app, sessions

    app = create_app()
    client = app.test_client()
    client.get("/")
    with client.session_transaction() as flask_session:
        session_id = flask_session["sid"]
    root = sessions.session_dir(session_id)
    (root / "uploads" / "a.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    return app, client, session_id, root


def _map(client, **params):
    body = {"csv_path": "uploads/a.csv"}
    body.update(params)
    return client.post("/api/jobs", json={"function": "matrix2map", "params": body})


def _rows():
    from app import config

    with sqlite3.connect(config.DB_PATH) as connection:
        return connection.execute("select count(*) from jobs").fetchone()[0]


def _rate_events(app):
    limiter = app.extensions["trajmap_submit_limiter"]
    return len(limiter._events.get("127.0.0.1", []))


def test_expired_queued_jobs_are_not_counted():
    from app import db, jobs

    db.init_db()
    jobs.create_job("ab" * 16, "matrix2map", {}, expires_at="2000-01-01T00:00:00+00:00")
    jobs.create_job("ab" * 16, "matrix2map", {}, expires_at="2099-01-01T00:00:00+00:00")
    assert jobs.count_queued() == 1


def test_low_storage_is_503_and_records_no_rate_event(monkeypatch):
    from app import admission

    app, client, _session_id, _root = _client()
    monkeypatch.setattr(admission, "storage_is_low", lambda extra_bytes=0, kept_bytes=None: True)
    response = _map(client)
    assert response.status_code == 503
    assert response.get_json()["error"] == (
        "The server is temporarily out of storage. Please try again later."
    )
    assert _rows() == 0
    assert _rate_events(app) == 0


def test_a_full_queue_is_503_and_records_no_rate_event(monkeypatch):
    from app import config, jobs

    app, client, _session_id, _root = _client()
    monkeypatch.setattr(config, "MAX_QUEUED_JOBS", 1)
    monkeypatch.setattr(config, "SUBMIT_RATE_MAX", 1)
    jobs.create_job("ab" * 16, "matrix2map", {}, expires_at="2099-01-01T00:00:00+00:00")
    response = _map(client)
    assert response.status_code == 503
    assert response.get_json()["error"] == "The job queue is full. Please try again later."
    assert _rows() == 1
    assert _rate_events(app) == 0


def test_a_dense_explicit_shift_step_is_422():
    _app, client, _session_id, _root = _client()
    response = client.post("/api/jobs", json={
        "function": "shift",
        "params": {
            "csv_path": "uploads/a.csv",
            "res1": 1,
            "res2": 1,
            "time1": 2,
            "time2": 200,
            "x_step": 1,
        },
    })
    assert response.status_code == 422
    assert response.get_json()["fields"]["x_step"] == (
        "Too many tick marks (max 100). Use a larger step."
    )
    assert _rows() == 0
    overflow = client.post("/api/jobs", json={
        "function": "shift",
        "params": {
            "csv_path": "uploads/a.csv",
            "res1": 1,
            "res2": 1,
            "time1": 2,
            "time2": 3,
            "x_min": -1e308,
            "x_max": 1e308,
            "x_tick": 1e-20,
        },
    })
    assert overflow.status_code == 422
    assert overflow.get_json()["fields"]["x_tick"] == (
        "Too many tick marks (max 100). Use a larger step."
    )
    assert _rows() == 0


def test_a_non_positive_shift_dpi_or_tick_is_422():
    _app, client, _session_id, _root = _client()
    base = {
        "csv_path": "uploads/a.csv",
        "res1": 1,
        "res2": 1,
        "time1": 2,
        "time2": 2,
    }
    for key, value, message in (
        ("dpi", 0, "dpi must be greater than 0."),
        ("x_tick", 0, "x_tick must be greater than 0."),
        ("y_tick", -1, "y_tick must be greater than 0."),
    ):
        response = client.post("/api/jobs", json={
            "function": "shift",
            "params": {**base, key: value},
        })
        assert response.status_code == 422
        assert response.get_json()["fields"][key] == message
        assert _rows() == 0


def test_a_bad_parameter_is_422_before_the_queue(monkeypatch):
    from app import config, jobs

    app, client, _session_id, _root = _client()
    monkeypatch.setattr(config, "MAX_QUEUED_JOBS", 1)
    jobs.create_job("ab" * 16, "matrix2map", {}, expires_at="2099-01-01T00:00:00+00:00")
    response = _map(client, vmin=5, vmax=1)
    assert response.status_code == 422
    assert _rate_events(app) == 0


def test_submitting_too_quickly_is_429(monkeypatch):
    from app import config

    _app, client, _session_id, _root = _client()
    monkeypatch.setattr(config, "SUBMIT_RATE_MAX", 1)
    monkeypatch.setattr(config, "SUBMIT_RATE_WINDOW_SECONDS", 60)
    assert _map(client).status_code == 200
    response = _map(client)
    assert response.status_code == 429
    retry = response.headers["Retry-After"]
    assert response.get_json()["error"] == (
        f"You are submitting too quickly. Please wait {retry} seconds."
    )
    assert _rows() == 1


def test_a_duplicate_child_skips_the_queue_and_the_rate(monkeypatch):
    from app import config, jobs

    app, client, _session_id, _root = _client()
    monkeypatch.setattr(config, "MAX_QUEUED_JOBS", 1)
    monkeypatch.setattr(config, "SUBMIT_RATE_MAX", 1)
    parent_id = jobs.create_job(
        "ab" * 16,
        "preprocess",
        {},
        expires_at="2099-01-01T00:00:00+00:00",
    )
    jobs.mark_finished(parent_id, ["matrix.csv"], {"n_residues": 1, "n_frames": 1})
    parent = jobs.get_job(parent_id)
    first = client.post("/api/jobs", json={
        "function": "matrix2map",
        "from_token": parent["token"],
        "params": {"title": "Map"},
    })
    assert first.status_code == 200
    assert _rate_events(app) == 1
    second = client.post("/api/jobs", json={
        "function": "matrix2map",
        "from_token": parent["token"],
        "params": {"title": "Map"},
    })
    assert second.status_code == 409
    assert second.get_json()["token"] == first.get_json()["token"]
    assert _rate_events(app) == 1
    assert _rows() == 2


def test_a_lost_child_race_is_409_after_one_rate_event(monkeypatch):
    from app import config, jobs

    app, client, _session_id, _root = _client()
    monkeypatch.setattr(config, "SUBMIT_RATE_MAX", 1)

    def lost(*_args, **_kwargs):
        return {"created": False, "token": "a" * 43}

    monkeypatch.setattr(jobs, "create_child_job", lost)
    parent_id = jobs.create_job(
        "ab" * 16,
        "preprocess",
        {},
        expires_at="2099-01-01T00:00:00+00:00",
    )
    jobs.mark_finished(parent_id, ["matrix.csv"], {})
    parent = jobs.get_job(parent_id)
    response = client.post("/api/jobs", json={
        "function": "matrix2map",
        "from_token": parent["token"],
        "params": {"title": "Map"},
    })
    assert response.status_code == 409
    assert response.get_json()["token"] == "a" * 43
    assert _rate_events(app) == 1
    assert jobs.count_queued() == 0


def test_sample_job_is_refused_when_storage_is_low(monkeypatch):
    from app import admission, config

    _app, client, session_id, _root = _client()
    monkeypatch.setattr(admission, "storage_is_low", lambda extra_bytes=0, kept_bytes=None: True)
    response = client.post("/api/jobs", json={
        "function": "matrix2map",
        "params": {"csv_path": {"sample": "protein_matrix"}},
    })
    assert response.status_code == 503
    assert response.get_json()["error"] == (
        "The server is temporarily out of storage. Please try again later."
    )
    uploads = config.SESSIONS_DIR / session_id / "uploads"
    names = [path.name for path in uploads.iterdir()] if uploads.is_dir() else []
    assert names == ["a.csv"]
    assert _rows() == 0
