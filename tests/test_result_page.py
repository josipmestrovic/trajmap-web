"""The public result page. No worker and no spawned process."""

from flask import request
from werkzeug.routing import Rule

from app import db, sessions


def _ready():
    db.init_db()


def test_a_static_file_does_not_refresh_a_stored_cookie():
    from app import create_app

    _ready()
    app = create_app()
    warmed = app.test_client()
    assert warmed.get("/").headers.getlist("Set-Cookie")
    response = warmed.get("/static/style.css")
    assert response.status_code == 200
    assert response.headers.getlist("Set-Cookie") == []


def test_is_token_request_includes_every_result_page():
    from app import create_app

    _ready()
    app = create_app()
    seen = {}

    @app.before_request
    def record():
        seen[request.path] = sessions.is_token_request()

    client = app.test_client()
    client.get("/")
    client.get("/results/" + ("ab" * 16))
    client.get("/api/jobs/" + ("ab" * 16))
    assert seen["/"] is False
    assert seen["/results/" + ("ab" * 16)] is False
    assert seen["/api/jobs/" + ("ab" * 16)] is False

    with app.test_request_context("/result/abc"):
        request.url_rule = Rule("/result/<path:token>", endpoint="pages.result_page")
        for args in ({"token": "abc"}, {"token": "A" * 43}, {"token": "ab" * 16}, None, {}):
            request.view_args = args
            assert sessions.is_token_request() is True


_PRIVATE = {
    "X-Robots-Tag": "noindex, nofollow",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
_NOT_FOUND = "Result not found. Check the link you were given."
_EXPIRED = (
    "Session expired. Your files and results are no longer available. "
    "Please upload your files again to start a new analysis."
)


def _clients(app):
    fresh = app.test_client()
    warmed = app.test_client()
    assert warmed.get("/").headers.getlist("Set-Cookie")
    return fresh, warmed


def _private(response):
    assert response.headers.getlist("Set-Cookie") == []
    for name, value in _PRIVATE.items():
        assert response.headers[name] == value
    assert b'<meta name="robots" content="noindex, nofollow">' in response.get_data()


def test_result_not_found_pages_are_identical():
    from app import create_app, jobs

    _ready()
    app = create_app()
    job_id = jobs.create_job("cd" * 16, "matrix2map", {})
    token = jobs.get_job(job_id)["token"]
    paths = (
        "/result/abc",
        "/result/" + ("B" * 43),
        "/result/" + job_id,
        "/result/" + token + "/x",
    )
    for client in _clients(app):
        bodies = []
        for path in paths:
            response = client.get(path)
            assert response.status_code == 404
            _private(response)
            text = response.get_data(as_text=True)
            assert _NOT_FOUND in text
            assert job_id not in text
            assert token not in text
            assert "abc" not in text
            assert "sessions/" not in text
            bodies.append(response.get_data())
        assert bodies[0] == bodies[1] == bodies[2] == bodies[3]


def test_a_trailing_slash_result_matches_the_page():
    from app import create_app, jobs

    _ready()
    app = create_app()
    job_id = jobs.create_job("cd" * 16, "matrix2map", {})
    token = jobs.get_job(job_id)["token"]
    for client in _clients(app):
        plain = client.get("/result/" + token)
        slashed = client.get("/result/" + token + "/")
        assert plain.status_code == slashed.status_code == 200
        assert plain.get_data() == slashed.get_data()
        _private(plain)
        _private(slashed)


def test_an_expired_or_tombstoned_result_shows_the_figma_sentence():
    from app import create_app, jobs

    _ready()
    app = create_app()
    session_id = "cd" * 16
    expired_id = jobs.create_job(
        session_id, "matrix2map", {}, expires_at="2000-01-01T00:00:00+00:00"
    )
    live_id = jobs.create_job(session_id, "matrix2map", {})
    live = jobs.get_job(live_id)
    jobs.add_tombstone(live["token"], live["expires_at"])
    cases = (
        jobs.get_job(expired_id)["token"],
        live["token"],
    )
    for client in _clients(app):
        for token in cases:
            response = client.get("/result/" + token)
            assert response.status_code == 200
            _private(response)
            text = response.get_data(as_text=True)
            assert text.count(_EXPIRED) == 1
            assert "Status:" not in text
            assert expired_id not in text
            assert live_id not in text
            assert session_id not in text
            assert "sessions/" not in text
