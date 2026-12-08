from pathlib import Path

import pytest

from app.core.errors import TrajMapError
from app.core.trajmap_core import csv2matrix


def _point_data_at(monkeypatch, tmp_path):
    from app import config

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SESSIONS_DIR", data / "sessions")
    monkeypatch.setattr(config, "SAMPLE_DIR", data / "sample")
    monkeypatch.setattr(config, "DB_PATH", data / "trajmap.db")
    return data


def _write(data, name, text, session_id="session-one"):
    uploads = data / "sessions" / session_id / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    (uploads / name).write_text(text, encoding="utf-8")
    return f"uploads/{name}"


@pytest.mark.parametrize("text", ["a,b\n1,inf\n", "a,b\n-inf,2\n", "a,b\n1,Infinity\n"])
def test_csv2matrix_rejects_infinity(tmp_path, text):
    path = tmp_path / "infinite.csv"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(TrajMapError, match="The CSV contains infinite \\(inf\\) values."):
        csv2matrix(str(path))


def test_csv2matrix_still_accepts_numbers_and_drops_the_reference_column(tmp_path):
    path = tmp_path / "ok.csv"
    path.write_text("1,2,3\n,1,4\n,2,6\n", encoding="utf-8")
    matrix = csv2matrix(str(path))
    assert list(matrix.columns) == ["2", "3"]
    assert matrix.shape == (2, 2)


def test_csv2matrix_does_not_report_the_absolute_path(tmp_path):
    missing = tmp_path / "missing.csv"
    with pytest.raises(TrajMapError, match="^The CSV file was not found.$"):
        csv2matrix(str(missing))


def test_preprocess_lists_the_pdb_only_when_the_core_wrote_it(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    def fake_preprocess(topology, trajectory, stride, molecule, out_csv, workdir):
        Path(workdir, "traj2pdb_output.pdb").write_bytes(b"ATOM")
        return {"n_residues": 4, "n_frames": 2, "molecule": molecule}

    monkeypatch.setattr(dispatcher, "preprocess", fake_preprocess)
    session_id = "session-one"
    params = {
        "topology_path": "uploads/topology.pdb",
        "trajectory_path": "uploads/trajectory.pdb",
        "molecule": "protein",
    }
    listed = dispatcher.run_job("preprocess", params, session_id, "job-pdb")
    assert listed["outputs"] == ["matrix.csv", "traj2pdb_output.pdb"]

    def fake_without_pdb(topology, trajectory, stride, molecule, out_csv, workdir):
        return {"n_residues": 4, "n_frames": 2, "molecule": molecule}

    monkeypatch.setattr(dispatcher, "preprocess", fake_without_pdb)
    missing = dispatcher.run_job("preprocess", params, session_id, "job-no-pdb")
    assert missing["outputs"] == ["matrix.csv"]


def test_pdb_download_is_limited_to_the_owning_session(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app import create_app

    app = create_app()
    owner = app.test_client()
    owner.get("/")
    with owner.session_transaction() as sess:
        session_id = sess["sid"]
    job_dir = data / "sessions" / session_id / "results" / "job-one"
    job_dir.mkdir(parents=True)
    (job_dir / "traj2pdb_output.pdb").write_bytes(b"ATOM")

    url = f"/api/results/files/{session_id}/job-one/traj2pdb_output.pdb"
    assert owner.get(url).data == b"ATOM"

    other = app.test_client()
    other.get("/")
    denied = other.get(url)
    assert denied.status_code == 403


@pytest.mark.parametrize(
    "function,params",
    [
        ("matrix2map", {"csv_path": "uploads/bad.csv", "title": "inf"}),
        (
            "matrix2shift",
            {"csv_path": "uploads/bad.csv", "res1": 1, "res2": 1, "time1": 2, "time2": 2},
        ),
        ("matrix_average", {"csv_paths": ["uploads/bad.csv", "uploads/ok.csv"]}),
        ("matrix_subtract", {"csv_path_a": "uploads/ok.csv", "csv_path_b": "uploads/bad.csv"}),
    ],
)
def test_matrix_jobs_reject_infinity(monkeypatch, tmp_path, function, params):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    _write(data, "bad.csv", "a,b\n1,inf\n")
    _write(data, "ok.csv", "a,b\n1,2\n")
    with pytest.raises(TrajMapError, match="infinite \\(inf\\) values"):
        dispatcher.run_job(function, params, "session-one", "job-inf")
