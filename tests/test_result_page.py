"""The public result page. No worker and no spawned process."""

from app import db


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
