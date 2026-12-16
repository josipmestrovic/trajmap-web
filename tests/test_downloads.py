"""The old session download URL is the same miss as any other token download."""


def test_the_old_files_url_is_the_token_404(monkeypatch, tmp_path):
    from app import config, create_app, jobs

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SESSIONS_DIR", data / "sessions")
    monkeypatch.setattr(config, "DB_PATH", data / "trajmap.db")
    app = create_app()
    client = app.test_client()
    client.get("/")
    with client.session_transaction() as sess:
        session_id = sess["sid"]
    job_id = jobs.create_job(session_id, "matrix2map", {})
    folder = data / "sessions" / session_id / "results" / job_id
    folder.mkdir(parents=True)
    (folder / "map.png").write_bytes(b"png")
    response = client.get(f"/api/results/files/{session_id}/{job_id}/map.png")
    reference = client.get("/api/jobs/" + ("B" * 43))
    assert response.status_code == 404
    assert response.get_data() == reference.get_data()
    assert b"png" not in response.data
    assert response.headers.getlist("Set-Cookie") == []
    assert (folder / "map.png").is_file()
