"""Example preview routes. The published example files stay unchanged."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _client():
    from app import create_app, db

    db.init_db()
    app = create_app()
    return app, app.test_client()


def _build_examples():
    from app import config

    spec = importlib.util.spec_from_file_location(
        "build_samples", ROOT / "scripts" / "build_samples.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.build_examples(Path(config.DATA_DIR))


def test_preview_posts_are_accepted_for_map_shift_and_average():
    _build_examples()
    _app, client = _client()
    for analysis, params in (
        ("map", {"title": "Map preview", "cmap": 0}),
        ("shift", {"title": "Shift preview", "res1": 46, "res2": 47, "time1": 2, "time2": 51}),
        ("average", {"title": "Average preview", "cmap": 2}),
    ):
        response = client.post(
            f"/api/examples/{analysis}/renders",
            json={"params": params},
        )
        assert response.status_code == 202
        assert response.get_json()["status"] == "queued"
        assert response.headers.getlist("Set-Cookie")


def test_preprocessing_and_difference_previews_are_400_and_unknown_is_404():
    _build_examples()
    _app, client = _client()
    for analysis in ("preprocessing", "difference"):
        response = client.post(
            f"/api/examples/{analysis}/renders",
            json={"params": {"title": "No"}},
        )
        assert response.status_code == 400
    missing = client.post("/api/examples/nope/renders", json={"params": {}})
    assert missing.status_code == 404
    bad = client.post("/api/examples/map/renders", json={"title": "No params"})
    assert bad.status_code == 400


def test_invalid_preview_params_are_422(monkeypatch):
    from app import config

    _build_examples()
    _app, client = _client()
    seismic = client.post(
        "/api/examples/map/renders",
        json={"params": {"cmap": 1, "vmin": 0, "vmax": 7}},
    )
    assert seismic.status_code == 422
    assert "fields" in seismic.get_json()
    monkeypatch.setattr(config, "MAX_TICKS", 1)
    dense = client.post(
        "/api/examples/map/renders",
        json={"params": {"cmap": 0, "x_major": 1, "y_major": 1}},
    )
    assert dense.status_code == 422


def test_preview_queue_and_rate_limits(monkeypatch):
    from app import config

    _build_examples()
    monkeypatch.setattr(config, "MAX_QUEUED_RENDERS", 1)
    _app, client = _client()
    first = client.post("/api/examples/map/renders", json={"params": {"title": "One"}})
    assert first.status_code == 202
    other = _app.test_client()
    full = other.post("/api/examples/shift/renders", json={"params": {"title": "Two"}})
    assert full.status_code == 503
    again = client.post("/api/examples/map/renders", json={"params": {"title": "Again"}})
    assert again.status_code == 202

    monkeypatch.setattr(config, "MAX_QUEUED_RENDERS", 20)
    monkeypatch.setattr(config, "RENDER_RATE_MAX", 1)
    _rate_app, limited = _client()
    assert limited.post(
        "/api/examples/map/renders", json={"params": {"title": "Rate"}}
    ).status_code == 202
    blocked = limited.post(
        "/api/examples/map/renders", json={"params": {"title": "Rate 2"}}
    )
    assert blocked.status_code == 429
    assert blocked.headers["Retry-After"]


def test_latest_and_download_need_the_same_cookie():
    from app import config
    from app.render_worker import run_once

    _build_examples()
    app, client = _client()
    posted = client.post(
        "/api/examples/map/renders",
        json={"params": {"title": "Cookie", "cmap": 1, "vmin": -7, "vmax": 7}},
    )
    assert posted.status_code == 202
    assert run_once() is True
    latest = client.get("/api/examples/map/renders/latest")
    assert latest.status_code == 200
    body = latest.get_json()
    assert body["latest"]["status"] == "finished"
    outputs = body["last_good"]["outputs"]
    assert outputs[0]["name"] == "map.png"
    assert outputs[0]["size"] > 0
    revision = body["last_good"]["revision"]
    download = client.get(f"/api/examples/map/renders/{revision}/map.png")
    assert download.status_code == 200
    assert download.headers["Content-Disposition"].startswith("attachment")
    inline = client.get(f"/api/examples/map/renders/{revision}/map.png?inline=1")
    assert inline.status_code == 200
    assert "attachment" not in inline.headers.get("Content-Disposition", "")
    page = client.get("/example/map").get_data(as_text=True)
    assert page.count(">Download map.png</a>") == 1
    assert "Open full size" in page
    assert f"/api/examples/map/renders/{revision}/map.png?inline=1" in page
    assert f'href="/api/examples/map/renders/{revision}/map.png"' in page
    assert "Try it yourself" in page
    assert "/analyze?sample=map" in page
    assert download.mimetype == "image/png"
    assert download.headers["X-Content-Type-Options"] == "nosniff"
    assert download.headers["Cache-Control"] == "no-store"
    assert download.headers["Vary"] == "Cookie"
    assert latest.headers["Cache-Control"] == "no-store"
    assert latest.headers["Vary"] == "Cookie"

    stranger = app.test_client()
    missing = stranger.get("/api/examples/map/renders/latest")
    assert missing.status_code == 404
    assert missing.headers.getlist("Set-Cookie") == []
    stolen = stranger.get(f"/api/examples/map/renders/{revision}/map.png")
    assert stolen.status_code == 404

    limiter = app.extensions["trajmap_lookup_limiter"]
    before = len(limiter._events.get("127.0.0.1", []))
    traversal = client.get(f"/api/examples/map/renders/{revision}/../map.png")
    old = client.get("/api/examples/map/renders/99/map.png")
    assert traversal.status_code == 404
    assert old.status_code == 404
    after = len(limiter._events.get("127.0.0.1", []))
    assert after == before
    assert not (config.SESSIONS_DIR / "unused").exists()
    sessions = list(config.SESSIONS_DIR.glob("*")) if config.SESSIONS_DIR.exists() else []
    assert sessions == []


def test_a_new_request_does_not_revive_an_expired_preview():
    import sqlite3

    from app import config
    from app.render_worker import run_once
    from app.renders import last_good_preview

    _build_examples()
    _app, client = _client()
    first = client.post(
        "/api/examples/map/renders",
        json={"params": {"title": "Old", "cmap": 0}},
    )
    assert first.status_code == 202
    assert run_once() is True
    cookie = first.headers.get("Set-Cookie", "").split(";", 1)[0]
    conn = sqlite3.connect(config.DB_PATH)
    try:
        conn.execute(
            "UPDATE renders SET created_at = ?",
            ("2000-01-01T00:00:00+00:00",),
        )
        conn.commit()
        preview_id = conn.execute("SELECT preview_id FROM renders").fetchone()[0]
    finally:
        conn.close()
    assert last_good_preview("map", preview_id) is None
    again = client.post(
        "/api/examples/map/renders",
        json={"params": {"title": "New", "cmap": 0}},
    )
    assert again.status_code == 202
    assert again.get_json()["revision"] == 1
    latest = client.get("/api/examples/map/renders/latest")
    assert latest.get_json()["last_good"] is None
    old = client.get("/api/examples/map/renders/1/map.png")
    assert old.status_code == 404
    assert cookie


def test_missing_examples_are_404_for_a_preview_post():
    _app, client = _client()
    response = client.post("/api/examples/map/renders", json={"params": {"title": "No"}})
    assert response.status_code == 404
