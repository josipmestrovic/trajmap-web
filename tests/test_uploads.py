"""Upload size checks. Admission before the body is read."""

import io

from werkzeug.test import EnvironBuilder


def _client(monkeypatch, mib):
    from app import config, create_app

    monkeypatch.setattr(config, "MAX_FILE_MIB", mib)
    monkeypatch.setattr(config, "CSV_INSPECT_MAX_MIB", min(config.CSV_INSPECT_MAX_MIB, mib))
    if config.MAX_JOB_INPUT_MIB < mib:
        monkeypatch.setattr(config, "MAX_JOB_INPUT_MIB", mib)
    app = create_app()
    client = app.test_client()
    client.get("/")
    return app, client


def test_a_declared_length_over_the_cap_is_413_before_a_file_is_saved(monkeypatch):
    from app import config, sessions

    _app, client = _client(monkeypatch, 1)
    with client.session_transaction() as flask_session:
        session_id = flask_session["sid"]
    payload = b"a" * (2 * 1024 * 1024)
    response = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(payload), "big.csv")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 413
    assert response.get_json()["error"] == (
        "File is 3 MiB. The maximum file size is 1 MiB."
    )
    uploads = sessions.session_dir(session_id) / "uploads"
    assert list(uploads.iterdir()) == []


def test_low_storage_is_503_before_the_body_is_saved(monkeypatch):
    from app import admission

    _app, client = _client(monkeypatch, 20)
    monkeypatch.setattr(admission, "storage_is_low", lambda extra_bytes=0: True)
    response = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"a,b\n1,2\n"), "a.csv")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 503
    assert response.get_json()["error"] == (
        "The server is temporarily out of storage. Please try again later."
    )


def test_content_length_uses_the_patched_file_limit(monkeypatch):
    from app import config, create_app

    monkeypatch.setattr(config, "MAX_FILE_MIB", 10)
    monkeypatch.setattr(config, "CSV_INSPECT_MAX_MIB", 10)
    monkeypatch.setattr(config, "MAX_JOB_INPUT_MIB", 20)
    app = create_app()
    assert app.config["MAX_CONTENT_LENGTH"] == 11 * 1024 * 1024


def test_a_truncated_body_leaves_no_upload(monkeypatch):
    from app import config, create_app, sessions
    from app.admission import slots

    monkeypatch.setattr(config, "MAX_FILE_MIB", 20)
    monkeypatch.setattr(config, "CSV_INSPECT_MAX_MIB", 20)
    app = create_app()
    client = app.test_client()
    client.get("/")
    with client.session_transaction() as flask_session:
        session_id = flask_session["sid"]
    builder = EnvironBuilder(
        method="POST",
        path="/api/upload",
        data={"file": (io.BytesIO(b"abc"), "a.csv")},
    )
    environ = builder.get_environ()
    environ["CONTENT_LENGTH"] = "8000000"
    environ["wsgi.input"] = io.BytesIO(b"")
    with app.request_context(environ):
        from flask import session as flask_session

        flask_session["sid"] = session_id
        response = app.ensure_sync(app.view_functions["api.upload"])()
    uploads = sessions.session_dir(session_id) / "uploads"
    assert list(uploads.iterdir()) == []
    assert slots.counts() == (0, 0)
    body, status = response
    assert status == 400
    assert body.get_json()["error"] == "The upload was interrupted."
