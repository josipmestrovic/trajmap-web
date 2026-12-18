"""Upload size checks. Admission before the body is read.

Role checks run after the body is parsed, because role is a form field.
A CSV is counted before the sidecar is written. A failed sidecar deletes the file.
"""

import io
import json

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


def test_a_file_at_the_cap_is_saved_despite_multipart_overhead(monkeypatch):
    from app import sessions

    _app, client = _client(monkeypatch, 1)
    with client.session_transaction() as flask_session:
        session_id = flask_session["sid"]
    payload = b"A" * (1024 * 1024)
    response = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(payload), "protein.pdb"), "role": "topology"},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200, response.get_json()
    uploads = sessions.session_dir(session_id) / "uploads"
    stored = [path for path in uploads.iterdir() if path.suffix == ".pdb"]
    assert len(stored) == 1
    assert stored[0].stat().st_size == len(payload)


def test_a_saved_file_over_the_cap_is_removed(monkeypatch):
    from app import sessions

    _app, client = _client(monkeypatch, 1)
    with client.session_transaction() as flask_session:
        session_id = flask_session["sid"]
    payload = b"A" * (1024 * 1024 + 1)
    response = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(payload), "protein.pdb"), "role": "topology"},
        content_type="multipart/form-data",
    )
    assert response.status_code == 413
    assert response.get_json()["error"] == (
        "File is 2 MiB. The maximum file size is 1 MiB."
    )
    uploads = sessions.session_dir(session_id) / "uploads"
    assert list(uploads.iterdir()) == []


def test_low_storage_is_503_before_the_body_is_saved(monkeypatch):
    from app import admission

    _app, client = _client(monkeypatch, 20)
    monkeypatch.setattr(admission, "storage_is_low", lambda extra_bytes=0, kept_bytes=None: True)
    response = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"a,b\n1,2\n"), "a.csv")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 503
    assert response.get_json()["error"] == (
        "The server is temporarily out of storage. Please try again later."
    )


def test_a_failed_save_releases_the_upload_slot(monkeypatch):
    from werkzeug.datastructures import FileStorage

    from app.admission import slots

    app, client = _client(monkeypatch, 20)
    app.config["PROPAGATE_EXCEPTIONS"] = False

    def boom(self, destination, buffer_size=16384):
        from pathlib import Path

        Path(destination).write_bytes(b"partial")
        raise OSError("disk full")

    monkeypatch.setattr(FileStorage, "save", boom)
    response = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"a,b\n1,2\n"), "a.csv")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 500
    assert slots.counts() == (0, 0)


def test_a_full_slot_does_not_consume_a_rate_event(monkeypatch):
    from app import config
    from app.admission import slots

    app, client = _client(monkeypatch, 20)
    monkeypatch.setattr(config, "MAX_CONCURRENT_UPLOADS", 1)
    monkeypatch.setattr(config, "MAX_CONCURRENT_UPLOADS_GLOBAL", 1)
    with client.session_transaction() as flask_session:
        session_id = flask_session["sid"]
    assert slots.try_acquire(session_id) is True
    response = client.post(
        "/api/upload",
        data={"file": (io.BytesIO(b"a,b\n1,2\n"), "a.csv")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 429
    assert "at once" in response.get_json()["error"]
    blocked, _wait = app.extensions["trajmap_upload_limiter"].check("127.0.0.1", 1, 60)
    assert blocked is False
    slots.release(session_id)
    assert slots.counts() == (0, 0)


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


def _post_role(client, name, role=None, body=b"ATOM\n"):
    fields = {"file": (io.BytesIO(body), name)}
    if role is not None:
        fields["role"] = role
    return client.post("/api/upload", data=fields, content_type="multipart/form-data")


def test_a_role_rejects_an_extension_it_does_not_accept(monkeypatch):
    from app import sessions

    _app, client = _client(monkeypatch, 20)
    with client.session_transaction() as flask_session:
        session_id = flask_session["sid"]
    response = _post_role(client, "protein.psf", "topology")
    assert response.status_code == 400
    assert response.get_json()["error"] == (
        '".psf" is not supported for topology. Accepted: .pdb, .gro.'
    )
    uploads = sessions.session_dir(session_id) / "uploads"
    assert list(uploads.iterdir()) == []


def test_each_role_accepts_its_extensions(monkeypatch):
    _app, client = _client(monkeypatch, 20)
    accepted = {
        "topology": ("protein.pdb", "protein.gro"),
        "trajectory": ("run.xtc", "run.nc", "run.pdb"),
        "matrix": ("map.csv",),
    }
    for role, names in accepted.items():
        for name in names:
            response = _post_role(client, name, role, b"a,b\n1,2\n")
            assert response.status_code == 200, (role, name, response.get_json())
            assert response.get_json()["path"].startswith("uploads/")


def test_a_role_rejects_another_roles_extension(monkeypatch):
    _app, client = _client(monkeypatch, 20)
    response = _post_role(client, "run.gro", "trajectory")
    assert response.status_code == 400
    assert response.get_json()["error"] == (
        '".gro" is not supported for trajectory. Accepted: .xtc, .nc, .pdb.'
    )
    response = _post_role(client, "map.pdb", "matrix")
    assert response.status_code == 400
    assert response.get_json()["error"] == (
        '".pdb" is not supported for matrix. Accepted: .csv.'
    )


def test_no_role_keeps_the_global_extension_set(monkeypatch):
    _app, client = _client(monkeypatch, 20)
    assert _post_role(client, "protein.gro").status_code == 200
    rejected = _post_role(client, "notes.txt")
    assert rejected.status_code == 400
    assert rejected.get_json()["error"] == (
        "Extension '.txt' is not allowed. Allowed: "
        "['csv', 'gro', 'nc', 'pdb', 'xtc']"
    )


def test_an_unknown_role_is_rejected(monkeypatch):
    _app, client = _client(monkeypatch, 20)
    response = _post_role(client, "protein.pdb", "banana")
    assert response.status_code == 400
    assert response.get_json()["error"] == "Unknown upload role."


def _uploads(client):
    from app import sessions

    with client.session_transaction() as flask_session:
        session_id = flask_session["sid"]
    return sessions.session_dir(session_id) / "uploads"


def test_a_csv_upload_stores_its_shape(monkeypatch):
    _app, client = _client(monkeypatch, 20)
    response = _post_role(client, "map.csv", "matrix", b"0,1\n1,2\n3,4\n")
    assert response.status_code == 200
    body = response.get_json()
    assert body["name"] == "map.csv"
    assert body["size_bytes"] == len(b"0,1\n1,2\n3,4\n")
    assert body["detected"] == {"n_residues": 2, "n_frames": 2}
    uploads = _uploads(client)
    stored = next(path for path in uploads.iterdir() if path.suffix == ".csv")
    sidecar = json.loads(stored.with_name(stored.name + ".meta.json").read_text(encoding="utf-8"))
    assert sidecar["name"] == "map.csv"
    assert sidecar["size_bytes"] == body["size_bytes"]
    assert sidecar["detected"] == body["detected"]


def test_a_non_csv_sidecar_has_no_detected_shape(monkeypatch):
    _app, client = _client(monkeypatch, 20)
    response = _post_role(client, "protein.pdb", "topology", b"ATOM\n")
    assert response.status_code == 200
    assert "detected" not in response.get_json()
    uploads = _uploads(client)
    stored = next(path for path in uploads.iterdir() if path.suffix == ".pdb")
    sidecar = json.loads(stored.with_name(stored.name + ".meta.json").read_text(encoding="utf-8"))
    assert sidecar == {"name": "protein.pdb", "size_bytes": len(b"ATOM\n")}


def test_a_ragged_csv_is_not_stored(monkeypatch):
    _app, client = _client(monkeypatch, 20)
    response = _post_role(client, "ragged.csv", "matrix", b"a,b\n1,2,3\n")
    assert response.status_code == 400
    assert response.get_json()["error"] == (
        "The CSV rows do not all have the same number of columns."
    )
    assert list(_uploads(client).iterdir()) == []


def test_a_csv_over_the_inspect_cap_stores_null(monkeypatch):
    from app import config

    _app, client = _client(monkeypatch, 20)
    monkeypatch.setattr(config, "CSV_INSPECT_MAX_MIB", 0)
    response = _post_role(client, "big.csv", "matrix", b"0,1\n1,2\n")
    assert response.status_code == 200
    assert response.get_json()["detected"] is None
    uploads = _uploads(client)
    assert any(path.suffix == ".csv" for path in uploads.iterdir())


def test_a_failed_sidecar_deletes_the_upload(monkeypatch):
    from app import csv_info

    _app, client = _client(monkeypatch, 20)

    def boom(_src, _dst):
        raise OSError("full")

    monkeypatch.setattr(csv_info.os, "replace", boom)
    response = _post_role(client, "map.csv", "matrix", b"0,1\n1,2\n")
    assert response.status_code == 500
    assert response.get_json()["error"] == "The upload could not be saved."
    assert list(_uploads(client).iterdir()) == []
