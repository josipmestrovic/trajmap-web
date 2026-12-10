"""The result download route must not create folders or leave the job directory."""

import pytest


def _point_data_at(monkeypatch, tmp_path):
    from app import config

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SESSIONS_DIR", data / "sessions")
    monkeypatch.setattr(config, "DB_PATH", data / "trajmap.db")
    return data


def _owner(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app import create_app, jobs

    app = create_app()
    client = app.test_client()
    client.get("/")
    with client.session_transaction() as sess:
        session_id = sess["sid"]
    job_id = jobs.create_job(session_id, "matrix2map", {})
    folder = data / "sessions" / session_id / "results" / job_id
    folder.mkdir(parents=True)
    (folder / "map.png").write_bytes(b"png")
    return data, client, session_id, job_id


def test_a_fake_job_id_does_not_create_a_folder(monkeypatch, tmp_path):
    data, client, session_id, _job_id = _owner(monkeypatch, tmp_path)
    before = {path.name for path in (data / "sessions" / session_id / "results").iterdir()}
    fake = "a" * 32
    response = client.get(f"/api/results/files/{session_id}/{fake}/map.png")
    assert response.status_code == 404
    assert response.get_json()["error"] == "Job not found."
    after = {path.name for path in (data / "sessions" / session_id / "results").iterdir()}
    assert after == before
    assert not (data / "sessions" / session_id / "results" / fake).exists()


def test_a_non_hex_job_id_is_rejected_before_the_lookup(monkeypatch, tmp_path):
    _data, client, session_id, _job_id = _owner(monkeypatch, tmp_path)
    from app import jobs

    def must_not_run(_job_id):
        raise AssertionError("get_job should not run")

    monkeypatch.setattr(jobs, "get_job", must_not_run)
    response = client.get(f"/api/results/files/{session_id}/not-hex/map.png")
    assert response.status_code == 404
    assert response.get_json()["error"] == "Job not found."


def test_another_session_cannot_download_or_read_the_job(monkeypatch, tmp_path):
    data, owner, session_id, job_id = _owner(monkeypatch, tmp_path)
    from app import create_app, jobs

    jobs.mark_failed(job_id, "secret failure text")
    other = create_app().test_client()
    other.get("/")
    download = other.get(f"/api/results/files/{session_id}/{job_id}/map.png")
    assert download.status_code == 404
    assert b"png" not in download.data
    assert "secret failure text" not in download.get_data(as_text=True)

    status = other.get(f"/api/jobs/{job_id}")
    assert status.status_code == 404
    assert "secret failure text" not in status.get_data(as_text=True)

    page = other.get(f"/results/{job_id}")
    assert page.status_code == 200
    assert "secret failure text" not in page.get_data(as_text=True)
    assert "does not belong" in page.get_data(as_text=True)
    assert (data / "sessions" / session_id / "results" / job_id).is_dir()


@pytest.mark.parametrize("name", ["..", "../secret", "..%2Fsecret", "%2e%2e", "map.png/../../secret"])
def test_a_filename_cannot_leave_the_job_folder(monkeypatch, tmp_path, name):
    _data, client, session_id, job_id = _owner(monkeypatch, tmp_path)
    response = client.get(f"/api/results/files/{session_id}/{job_id}/{name}")
    assert response.status_code == 404
    assert b"png" not in response.data


def test_the_owner_can_still_download(monkeypatch, tmp_path):
    _data, client, session_id, job_id = _owner(monkeypatch, tmp_path)
    response = client.get(f"/api/results/files/{session_id}/{job_id}/map.png")
    assert response.status_code == 200
    assert response.data == b"png"
