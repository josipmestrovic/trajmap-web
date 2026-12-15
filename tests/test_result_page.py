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
