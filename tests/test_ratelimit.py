"""Lookup rate limit. The clock is fake. No sleeps."""

import threading

from app.ratelimit import MAX_TRACKED_KEYS, SlidingWindow


def _window(now):
    return SlidingWindow(clock=lambda: now["t"])


def test_the_window_allows_up_to_max_then_blocks():
    now = {"t": 0.0}
    window = _window(now)
    for _ in range(3):
        assert window.check("a", 3, 60) == (False, 0)
        window.record("a", 60)
    assert window.check("a", 3, 60)[0] is True


def test_retry_after_rounds_up_and_is_at_least_one():
    now = {"t": 0.0}
    window = _window(now)
    window.record("a", 60)
    blocked, retry = window.check("a", 1, 60)
    assert blocked is True
    assert retry == 60
    now["t"] = 59.2
    blocked, retry = window.check("a", 1, 60)
    assert blocked is True
    assert retry == 1


def test_failures_leave_the_window_when_the_clock_moves():
    now = {"t": 0.0}
    window = _window(now)
    window.record("a", 60)
    now["t"] = 60.0
    assert window.check("a", 1, 60) == (False, 0)


def test_keys_are_independent():
    now = {"t": 0.0}
    window = _window(now)
    window.record("a", 60)
    assert window.check("a", 1, 60)[0] is True
    assert window.check("b", 1, 60) == (False, 0)


def test_idle_keys_are_pruned():
    now = {"t": 0.0}
    window = _window(now)
    window.record("idle", 10)
    now["t"] = 10.0
    window.check("other", 5, 10)
    assert "idle" not in window._events


def test_the_key_cap_stops_the_map_growing():
    now = {"t": 0.0}
    window = _window(now)
    window.record("old", 100)
    now["t"] = 1.0
    for index in range(MAX_TRACKED_KEYS - 1):
        window.record(f"k{index}", 100)
    now["t"] = 2.0
    window.record("new", 100)
    assert len(window._events) == MAX_TRACKED_KEYS
    assert "new" in window._events
    assert "old" not in window._events


def test_a_changed_max_or_window_applies_on_the_next_call():
    now = {"t": 0.0}
    window = _window(now)
    for _ in range(3):
        window.record("a", 100)
    assert window.check("a", 5, 100) == (False, 0)
    assert window.check("a", 3, 100)[0] is True
    now["t"] = 50.0
    assert window.check("a", 3, 40) == (False, 0)


def test_concurrent_records_keep_every_event():
    window = SlidingWindow(clock=lambda: 0.0)

    def work():
        for _ in range(10):
            window.record("a", 60)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(window._events["a"]) == 80


def _limited_app(monkeypatch, max_events=3, window=60):
    from app import config, create_app

    monkeypatch.setattr(config, "LOOKUP_FAILURE_MAX", max_events)
    monkeypatch.setattr(config, "LOOKUP_WINDOW_SECONDS", window)
    app = create_app()
    now = {"t": 1000.0}
    limiter = app.extensions.get("trajmap_lookup_limiter")
    if limiter is not None:
        limiter.clock = lambda: now["t"]
    return app, now


def _token():
    from app import jobs

    job_id = jobs.create_job("ab" * 16, "matrix2map", {})
    return jobs.get_job(job_id)["token"]


def test_three_misses_then_the_fourth_lookup_is_blocked(monkeypatch):
    app, _now = _limited_app(monkeypatch)
    client = app.test_client()
    unknown = "C" * 43
    assert client.get("/api/jobs/" + unknown).status_code == 404
    assert client.get("/result/" + unknown).status_code == 404
    assert client.get("/api/results/" + unknown + "/map.png").status_code == 404
    assert client.get("/api/jobs/" + unknown).status_code == 429


def test_a_blocked_address_cannot_confirm_a_valid_token(monkeypatch):
    from app import jobs

    app, _now = _limited_app(monkeypatch)
    token = _token()
    client = app.test_client()
    unknown = "C" * 43
    for _ in range(3):
        assert client.get("/api/jobs/" + unknown).status_code == 404

    def boom(*_args, **_kwargs):
        raise AssertionError("lookup ran")

    monkeypatch.setattr(jobs, "get_job_by_token", boom)
    assert client.get("/api/jobs/" + token).status_code == 429
    assert client.get("/result/" + token).status_code == 429
    assert client.get("/api/results/" + token + "/map.png").status_code == 429


def test_another_address_is_not_blocked(monkeypatch):
    app, _now = _limited_app(monkeypatch)
    token = _token()
    client = app.test_client()
    unknown = "C" * 43
    for _ in range(3):
        assert client.get("/api/jobs/" + unknown).status_code == 404
    other = app.test_client()
    response = other.get("/api/jobs/" + token, environ_base={"REMOTE_ADDR": "203.0.113.5"})
    assert response.status_code == 200


def test_the_block_ends_when_the_clock_passes_the_window(monkeypatch):
    app, now = _limited_app(monkeypatch)
    token = _token()
    client = app.test_client()
    unknown = "C" * 43
    for _ in range(3):
        assert client.get("/api/jobs/" + unknown).status_code == 404
    now["t"] = 1060.0
    assert client.get("/api/jobs/" + token).status_code == 200


def test_successful_lookups_do_not_count(monkeypatch):
    app, _now = _limited_app(monkeypatch)
    token = _token()
    client = app.test_client()
    for _ in range(10):
        assert client.get("/api/jobs/" + token).status_code == 200
    assert client.get("/api/jobs/" + ("C" * 43)).status_code == 404


def test_a_blocked_response_does_not_extend_the_block(monkeypatch):
    app, now = _limited_app(monkeypatch)
    token = _token()
    client = app.test_client()
    unknown = "C" * 43
    for _ in range(3):
        assert client.get("/api/jobs/" + unknown).status_code == 404
    now["t"] = 1010.0
    assert client.get("/api/jobs/" + token).status_code == 429
    now["t"] = 1060.0
    assert client.get("/api/jobs/" + token).status_code == 200


def test_a_session_route_is_not_limited(monkeypatch):
    from app import jobs

    app, _now = _limited_app(monkeypatch)
    job_id = jobs.create_job("ab" * 16, "matrix2map", {})
    client = app.test_client()
    unknown = "C" * 43
    for _ in range(3):
        assert client.get("/api/jobs/" + unknown).status_code == 404
    assert client.get("/").status_code == 200
    assert client.get("/static/style.css").status_code == 200
    assert client.get("/api/jobs/" + job_id).status_code == 404


def test_a_forwarded_for_header_does_not_change_the_client(monkeypatch):
    app, _now = _limited_app(monkeypatch)
    token = _token()
    client = app.test_client()
    unknown = "C" * 43
    for _ in range(3):
        assert client.get("/api/jobs/" + unknown).status_code == 404
    blocked = client.get("/api/jobs/" + token, headers={"X-Forwarded-For": "203.0.113.9"})
    assert blocked.status_code == 429
    other = app.test_client()
    response = other.get(
        "/api/jobs/" + token,
        headers={"X-Forwarded-For": "127.0.0.1"},
        environ_base={"REMOTE_ADDR": "198.51.100.7"},
    )
    assert response.status_code == 200


def test_an_expired_page_does_not_count_but_its_download_does(monkeypatch):
    from app import jobs

    app, _now = _limited_app(monkeypatch)
    job_id = jobs.create_job(
        "ab" * 16, "matrix2map", {}, expires_at="2000-01-01T00:00:00+00:00"
    )
    token = jobs.get_job(job_id)["token"]
    client = app.test_client()
    for _ in range(5):
        assert client.get("/result/" + token).status_code == 200
    for _ in range(3):
        assert client.get("/api/results/" + token + "/map.png").status_code == 404
    assert client.get("/api/results/" + token + "/map.png").status_code == 429
