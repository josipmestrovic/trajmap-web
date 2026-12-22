"""Token downloads. No worker and no spawned process."""

from app import db


def _ready():
    db.init_db()


def _session():
    return "ab" * 16


def _place(session_id, job_id, name, payload=b"png"):
    from app import config

    folder = config.SESSIONS_DIR / session_id / "results" / job_id
    folder.mkdir(parents=True)
    (folder / name).write_bytes(payload)
    return folder


def test_output_file_returns_a_finished_jobs_real_file():
    from app import jobs
    from app.result_view import output_file

    _ready()
    session_id = _session()
    job_id = jobs.create_job(session_id, "matrix2map", {})
    jobs.mark_finished(job_id, ["map.png"], {})
    folder = _place(session_id, job_id, "map.png")
    found = output_file(jobs.get_job(job_id)["token"], "map.png")
    assert found == (folder.resolve(), "map.png")


def test_output_file_rejects_an_unsafe_or_unlisted_name():
    from app import config, jobs
    from app.result_view import output_file

    _ready()
    session_id = _session()
    job_id = jobs.create_job(session_id, "matrix2map", {})
    jobs.mark_finished(job_id, ["map.png"], {})
    _place(session_id, job_id, "map.png")
    token = jobs.get_job(job_id)["token"]
    before = list(config.SESSIONS_DIR.rglob("*")) if config.SESSIONS_DIR.exists() else []
    for name in ("nope.png", "..", "../map.png", "a/b", "a\\b", "map.png ", ".", ""):
        assert output_file(token, name) is None
    assert output_file("abc", "map.png") is None
    after = list(config.SESSIONS_DIR.rglob("*"))
    assert after == before


def test_output_file_rejects_a_listed_name_that_is_not_on_disk():
    from app import config, jobs
    from app.result_view import output_file

    _ready()
    session_id = _session()
    job_id = jobs.create_job(session_id, "matrix2map", {})
    jobs.mark_finished(job_id, ["map.png"], {})
    (config.SESSIONS_DIR / session_id / "results" / job_id).mkdir(parents=True)
    assert output_file(jobs.get_job(job_id)["token"], "map.png") is None


def test_output_file_rejects_expired_tombstoned_and_unfinished_jobs():
    from app import jobs
    from app.result_view import output_file

    _ready()
    session_id = _session()

    def finished_with_file(**kwargs):
        job_id = jobs.create_job(session_id, "matrix2map", {}, **kwargs)
        jobs.mark_finished(job_id, ["map.png"], {})
        _place(session_id, job_id, "map.png")
        return job_id

    expired_id = finished_with_file(expires_at="2000-01-01T00:00:00+00:00")
    assert output_file(jobs.get_job(expired_id)["token"], "map.png") is None

    buried_id = finished_with_file()
    buried = jobs.get_job(buried_id)
    jobs.add_tombstone(buried["token"], buried["expires_at"])
    assert output_file(buried["token"], "map.png") is None

    for status in ("queued", "running", "failed", "timeout", "interrupted", "resource_limit"):
        job_id = finished_with_file()
        if status == "failed":
            jobs.mark_ended(job_id, status, "ended")
        elif status in ("timeout", "interrupted", "resource_limit"):
            jobs.mark_ended(job_id, status, "ended")
        else:
            conn = db.get_connection()
            try:
                conn.execute("UPDATE jobs SET status = ? WHERE id = ?", (status, job_id))
                conn.commit()
            finally:
                conn.close()
        assert output_file(jobs.get_job(job_id)["token"], "map.png") is None


_PRIVATE = {
    "X-Robots-Tag": "noindex, nofollow",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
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


def _finished_map(payload=b"png-bytes"):
    from app import jobs

    session_id = _session()
    job_id = jobs.create_job(session_id, "matrix2map", {})
    jobs.mark_finished(job_id, ["map.png"], {})
    _place(session_id, job_id, "map.png", payload)
    return job_id, jobs.get_job(job_id)["token"]


def test_a_finished_download_returns_the_bytes_without_a_cookie():
    from app import create_app

    _ready()
    app = create_app()
    _job_id, token = _finished_map()
    for client in _clients(app):
        response = client.get("/api/results/" + token + "/map.png")
        assert response.status_code == 200
        assert response.data == b"png-bytes"
        assert response.headers["Content-Disposition"] == "attachment; filename=map.png"
        _private(response)
        assert response.headers["Cache-Control"] == "no-store"


def test_every_download_miss_is_one_json_404():
    from app import config, create_app, jobs

    _ready()
    app = create_app()
    job_id, token = _finished_map()
    listed = jobs.create_job(_session(), "matrix2map", {})
    jobs.mark_finished(listed, ["map.png"], {})
    (config.SESSIONS_DIR / _session() / "results" / listed).mkdir(parents=True)
    missing_token = jobs.get_job(listed)["token"]
    paths = (
        "/api/results/" + ("C" * 43) + "/map.png",
        "/api/results/abc/map.png",
        "/api/results/" + token + "/nope.png",
        "/api/results/" + missing_token + "/map.png",
        "/api/results/" + token + "/../x",
        "/api/results/" + token + "/%2e%2e%2fx",
        "/api/results/" + token + "/..%5cx",
        "/api/results/" + token + "/a\\b",
        "/api/results/" + token + "/C:/map.png",
        "/api/results/" + token + "/map.png/x",
        "/api/results/" + token + "/map.png/",
        "/api/results/" + token,
        "/api/results/" + job_id + "/map.png",
    )
    for client in _clients(app):
        reference = client.get("/api/jobs/" + ("B" * 43))
        assert reference.status_code == 404
        bodies = []
        for path in paths:
            response = client.get(path)
            assert response.status_code == 404
            _private(response)
            assert response.get_data() == reference.get_data()
            assert job_id not in response.get_data(as_text=True)
            bodies.append(response.get_data())
        assert len(set(bodies)) == 1


def test_an_expired_download_is_404_while_the_page_is_200():
    from app import create_app, jobs

    _ready()
    app = create_app()
    session_id = _session()
    job_id = jobs.create_job(
        session_id, "matrix2map", {}, expires_at="2000-01-01T00:00:00+00:00"
    )
    jobs.mark_finished(job_id, ["map.png"], {})
    _place(session_id, job_id, "map.png")
    token = jobs.get_job(job_id)["token"]
    for client in _clients(app):
        page = client.get("/result/" + token)
        download = client.get("/api/results/" + token + "/map.png")
        reference = client.get("/api/jobs/" + ("B" * 43))
        assert page.status_code == 200
        assert _EXPIRED in page.get_data(as_text=True)
        assert download.status_code == 404
        assert download.get_data() == reference.get_data()
        _private(page)
        _private(download)


def test_a_tombstoned_download_is_404_while_the_page_is_200():
    from app import create_app, jobs

    _ready()
    app = create_app()
    job_id, token = _finished_map()
    jobs.add_tombstone(token, jobs.get_job(job_id)["expires_at"])
    for client in _clients(app):
        page = client.get("/result/" + token)
        download = client.get("/api/results/" + token + "/map.png")
        reference = client.get("/api/jobs/" + ("B" * 43))
        assert page.status_code == 200
        assert _EXPIRED in page.get_data(as_text=True)
        assert download.status_code == 404
        assert download.get_data() == reference.get_data()
        _private(download)


def test_a_queued_file_is_not_served():
    from app import create_app, jobs

    _ready()
    app = create_app()
    session_id = _session()
    job_id = jobs.create_job(session_id, "matrix2map", {})
    _place(session_id, job_id, "map.png", b"partial")
    token = jobs.get_job(job_id)["token"]
    client = app.test_client()
    response = client.get("/api/results/" + token + "/map.png")
    reference = client.get("/api/jobs/" + ("B" * 43))
    assert response.status_code == 404
    assert response.get_data() == reference.get_data()
    assert b"partial" not in response.data
    _private(response)


def test_a_running_file_is_not_served():
    from app import create_app, jobs

    _ready()
    app = create_app()
    session_id = _session()
    job_id = jobs.create_job(session_id, "matrix2map", {})
    jobs.claim_next_job()
    _place(session_id, job_id, "map.png", b"partial")
    token = jobs.get_job(job_id)["token"]
    client = app.test_client()
    response = client.get("/api/results/" + token + "/map.png")
    reference = client.get("/api/jobs/" + ("B" * 43))
    assert response.status_code == 404
    assert response.get_data() == reference.get_data()
    assert b"partial" not in response.data
    _private(response)


def test_a_failed_job_file_is_not_served():
    from app import create_app, jobs

    _ready()
    app = create_app()
    client = app.test_client()
    for status in ("failed", "timeout", "interrupted", "resource_limit"):
        session_id = _session()
        job_id = jobs.create_job(session_id, "matrix2map", {})
        jobs.mark_finished(job_id, ["map.png"], {})
        _place(session_id, job_id, "map.png", b"partial")
        jobs.mark_ended(job_id, status, "ended")
        token = jobs.get_job(job_id)["token"]
        response = client.get("/api/results/" + token + "/map.png")
        reference = client.get("/api/jobs/" + ("B" * 43))
        assert response.status_code == 404
        assert response.get_data() == reference.get_data()
        assert b"partial" not in response.data
        _private(response)


def test_the_old_files_url_is_not_a_session_download():
    from flask import request

    from app import create_app, jobs

    _ready()
    app = create_app()
    seen = {}

    @app.before_request
    def record():
        seen[request.path] = request.endpoint

    client = app.test_client()
    assert client.get("/").headers.getlist("Set-Cookie")
    with client.session_transaction() as sess:
        session_id = sess["sid"]
    job_id = jobs.create_job(session_id, "matrix2map", {})
    _place(session_id, job_id, "map.png", b"png")
    path = f"/api/results/files/{session_id}/{job_id}/map.png"
    response = client.get(path)
    reference = client.get("/api/jobs/" + ("B" * 43))
    assert response.status_code == 404
    assert response.get_data() == reference.get_data()
    assert b"png" not in response.data
    assert response.headers.getlist("Set-Cookie") == []
    assert seen[path] == "api.download_by_token"


def test_is_token_request_includes_every_token_download():
    from flask import request
    from werkzeug.routing import Rule

    from app import create_app, sessions

    _ready()
    app = create_app()
    seen = {}

    @app.before_request
    def record():
        seen[request.path] = sessions.is_token_request()

    client = app.test_client()
    client.get("/")
    client.get("/api/jobs/" + ("ab" * 16))
    assert seen["/"] is False
    assert seen["/api/jobs/" + ("ab" * 16)] is True

    with app.test_request_context("/api/results/abc/map.png"):
        request.url_rule = Rule("/api/results/<path:rest>", endpoint="api.download_by_token")
        for args in (
            {"rest": "abc/map.png"},
            {"rest": ("ab" * 16) + "/map.png"},
            {"rest": "not-a-token"},
            None,
            {},
        ):
            request.view_args = args
            assert sessions.is_token_request() is True


def test_inline_png_is_shown_and_other_files_stay_attachments():
    from app import create_app, jobs

    _ready()
    app = create_app()
    job_id, token = _finished_map(b"\x89PNG\r\n")
    client = app.test_client()
    plain = client.get("/api/results/" + token + "/map.png")
    inline = client.get("/api/results/" + token + "/map.png?inline=1")
    assert plain.headers["Content-Disposition"] == "attachment; filename=map.png"
    assert inline.status_code == 200
    assert inline.mimetype == "image/png"
    assert "attachment" not in inline.headers.get("Content-Disposition", "")
    assert inline.headers["X-Content-Type-Options"] == "nosniff"
    assert inline.headers["Cache-Control"] == "no-store"
    assert inline.headers["X-Robots-Tag"] == "noindex, nofollow"
    assert inline.headers["Referrer-Policy"] == "no-referrer"
    from app import config

    folder = config.SESSIONS_DIR / jobs.get_job(job_id)["session_id"] / "results" / job_id
    (folder / "matrix.csv").write_bytes(b"1,2\n")
    jobs.mark_finished(job_id, ["map.png", "matrix.csv"], {})
    csv_inline = client.get("/api/results/" + token + "/matrix.csv?inline=1")
    assert csv_inline.headers["Content-Disposition"] == "attachment; filename=matrix.csv"


def test_a_png_download_is_image_png_and_nosniff():
    from app import create_app

    _ready()
    app = create_app()
    _job_id, token = _finished_map(b"\x89PNG\r\n")
    response = app.test_client().get("/api/results/" + token + "/map.png")
    assert response.status_code == 200
    assert response.headers["Content-Type"] == "image/png"
    assert response.headers["Content-Disposition"] == "attachment; filename=map.png"
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_a_csv_download_is_text_csv():
    from app import create_app, jobs

    _ready()
    app = create_app()
    session_id = _session()
    job_id = jobs.create_job(session_id, "matrix_subtract", {})
    jobs.mark_finished(job_id, ["difference.csv"], {})
    _place(session_id, job_id, "difference.csv", b"a,b\n")
    token = jobs.get_job(job_id)["token"]
    response = app.test_client().get("/api/results/" + token + "/difference.csv")
    assert response.status_code == 200
    assert response.headers["Content-Type"].split(";", 1)[0] == "text/csv"
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_a_pdb_download_is_chemical_x_pdb():
    from app import create_app, jobs

    _ready()
    app = create_app()
    session_id = _session()
    job_id = jobs.create_job(session_id, "preprocess", {})
    jobs.mark_finished(job_id, ["traj2pdb_output.pdb"], {})
    _place(session_id, job_id, "traj2pdb_output.pdb", b"ATOM\n")
    token = jobs.get_job(job_id)["token"]
    response = app.test_client().get("/api/results/" + token + "/traj2pdb_output.pdb")
    assert response.status_code == 200
    assert response.headers["Content-Type"] == "chemical/x-pdb"
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_an_unknown_extension_is_not_served():
    from app import create_app, jobs

    _ready()
    app = create_app()
    session_id = _session()
    job_id = jobs.create_job(session_id, "matrix2map", {})
    jobs.mark_finished(job_id, ["notes.txt"], {})
    _place(session_id, job_id, "notes.txt", b"secret")
    token = jobs.get_job(job_id)["token"]
    response = app.test_client().get("/api/results/" + token + "/notes.txt")
    reference = app.test_client().get("/api/jobs/" + ("B" * 43))
    assert response.status_code == 404
    assert response.get_data() == reference.get_data()
    assert b"secret" not in response.data
    assert response.headers.get("X-Content-Type-Options") is None
