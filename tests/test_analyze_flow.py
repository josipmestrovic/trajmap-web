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
    from app import jobs

    job_id = jobs.create_job(session_id, "preprocess", {})
    job_dir = data / "sessions" / session_id / "results" / job_id
    job_dir.mkdir(parents=True)
    (job_dir / "traj2pdb_output.pdb").write_bytes(b"ATOM")

    url = f"/api/results/files/{session_id}/{job_id}/traj2pdb_output.pdb"
    assert owner.get(url).data == b"ATOM"

    other = app.test_client()
    other.get("/")
    denied = other.get(url)
    assert denied.status_code == 404
    assert denied.get_json()["error"] == "Job not found."
    assert b"ATOM" not in denied.data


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


def test_matrices_are_the_callers_finished_csvs_newest_first(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app import create_app, jobs

    app = create_app()
    owner = app.test_client()
    owner.get("/")
    with owner.session_transaction() as sess:
        session_id = sess["sid"]

    older = jobs.create_job(session_id, "preprocess", {})
    jobs.mark_finished(older, ["matrix.csv"], {"n_residues": 3, "n_frames": 4})
    shift = jobs.create_job(session_id, "matrix2shift", {})
    jobs.mark_finished(shift, ["shift.csv"], {"n_points": 3})
    queued = jobs.create_job(session_id, "matrix_average", {})
    newer = jobs.create_job(session_id, "matrix_subtract", {})
    jobs.mark_finished(newer, ["difference.csv"], {})

    body = owner.get("/api/matrices").get_json()
    matrices = body["matrices"]
    assert [item["job_id"] for item in matrices] == [newer, older]
    assert matrices[0]["label"] == "Difference"
    assert matrices[0]["path"] == f"results/{newer}/difference.csv"
    assert "n_residues" not in matrices[0]
    assert matrices[1]["label"] == "Preprocess"
    assert matrices[1]["n_residues"] == 3
    assert matrices[1]["n_frames"] == 4
    assert matrices[1]["path"] == f"results/{older}/matrix.csv"

    status = owner.get(f"/api/jobs/{older}").get_json()
    assert status["session_id"] == session_id

    other = app.test_client()
    other.get("/")
    assert other.get("/api/matrices").get_json() == {"matrices": []}
    assert other.get(f"/api/jobs/{older}").status_code == 404
    assert queued


def test_preprocess_labels_include_the_trajectory_name(monkeypatch, tmp_path):
    _point_data_at(monkeypatch, tmp_path)
    from app import create_app, jobs

    app = create_app()
    client = app.test_client()
    client.get("/")
    with client.session_transaction() as sess:
        session_id = sess["sid"]

    first = jobs.create_job(session_id, "preprocess", {
        "topology_path": "uploads/top.gro",
        "trajectory_path": "uploads/" + "a" * 32 + "_op_30223_m0.xtc",
    })
    jobs.mark_finished(first, ["matrix.csv"], {"n_residues": 40, "n_frames": 50})
    second = jobs.create_job(session_id, "preprocess", {
        "trajectory_path": "uploads/" + "b" * 32 + "_op_30223_m1.xtc",
    })
    jobs.mark_finished(second, ["matrix.csv"], {"n_residues": 40, "n_frames": 50})

    labels = [item["label"] for item in client.get("/api/matrices").get_json()["matrices"]]
    assert "op_30223_m1.xtc" in labels[0]
    assert "op_30223_m0.xtc" in labels[1]
    assert labels[0] != labels[1]
    assert "40" not in labels[0]

    averaged = jobs.create_job(session_id, "matrix_average", {
        "csv_paths": [
            "uploads/" + "c" * 32 + "_op_30223_m0.csv",
            "uploads/" + "d" * 32 + "_op_30223_m1.csv",
        ],
    })
    jobs.mark_finished(averaged, ["average.csv"], {"n_matrices": 2})
    newest = client.get("/api/matrices").get_json()["matrices"][0]
    assert newest["label"] == "Average op_30223_m0.csv + op_30223_m1.csv"
    assert newest["created_at"]


def test_combined_results_name_the_source_trajectories(monkeypatch, tmp_path):
    _point_data_at(monkeypatch, tmp_path)
    from app import create_app, jobs

    app = create_app()
    client = app.test_client()
    client.get("/")
    with client.session_transaction() as sess:
        session_id = sess["sid"]

    def finish_preprocess(filename):
        job_id = jobs.create_job(session_id, "preprocess", {
            "trajectory_path": "uploads/" + "a" * 32 + "_" + filename,
        })
        jobs.mark_finished(job_id, ["matrix.csv"], {"n_residues": 40, "n_frames": 50})
        return job_id

    names = [f"op_30223_m{index}.xtc" for index in range(4)]
    ids = [finish_preprocess(name) for name in names]

    def result(job_id):
        return f"results/{job_id}/matrix.csv"

    pair = jobs.create_job(session_id, "matrix_average", {
        "csv_paths": [result(ids[0]), result(ids[1])],
    })
    jobs.mark_finished(pair, ["average.csv"], {})
    other = jobs.create_job(session_id, "matrix_average", {
        "csv_paths": [result(ids[0]), result(ids[2])],
    })
    jobs.mark_finished(other, ["average.csv"], {})
    wide = jobs.create_job(session_id, "matrix_average", {
        "csv_paths": [result(job_id) for job_id in ids],
    })
    jobs.mark_finished(wide, ["average.csv"], {})
    difference = jobs.create_job(session_id, "matrix_subtract", {
        "csv_path_a": result(ids[0]),
        "csv_path_b": result(ids[1]),
    })
    jobs.mark_finished(difference, ["difference.csv"], {})

    outsider = jobs.create_job("other-session", "preprocess", {
        "trajectory_path": "uploads/" + "b" * 32 + "_secret_other.xtc",
    })
    jobs.mark_finished(outsider, ["matrix.csv"], {"n_residues": 40, "n_frames": 50})
    hidden = jobs.create_job(session_id, "matrix_average", {
        "csv_paths": [f"results/{outsider}/matrix.csv", result(ids[0])],
    })
    jobs.mark_finished(hidden, ["average.csv"], {})

    by_id = {
        item["job_id"]: item["label"]
        for item in client.get("/api/matrices").get_json()["matrices"]
    }
    assert by_id[pair] == "Average op_30223_m0.xtc + op_30223_m1.xtc"
    assert by_id[other] == "Average op_30223_m0.xtc + op_30223_m2.xtc"
    assert by_id[pair] != by_id[other]
    assert "op_30223_m0.xtc" in by_id[difference]
    assert "op_30223_m1.xtc" in by_id[difference]
    assert by_id[difference] == "Difference op_30223_m0.xtc - op_30223_m1.xtc"
    assert by_id[wide] == "Average op_30223_m0.xtc + op_30223_m1.xtc + 2 more"
    assert "secret_other.xtc" not in by_id[hidden]
    assert by_id[hidden] == "Average matrix.csv + op_30223_m0.xtc"


def test_a_listed_matrix_can_be_averaged_and_drawn(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    session_id = "session-one"
    paths = [
        _write(data, "a.csv", "a,b\n1,2\n3,4\n"),
        _write(data, "b.csv", "a,b\n5,6\n7,8\n"),
        _write(data, "c.csv", "a,b\n9,0\n1,2\n"),
    ]
    averaged = dispatcher.run_job(
        "matrix_average",
        {"csv_paths": paths},
        session_id,
        "job-average",
    )
    assert averaged["outputs"] == ["average.csv"]

    seen = []

    def fake_render_map(matrix, out_png, title, **kwargs):
        seen.append({"shape": matrix.shape, **kwargs})
        Path(out_png).write_bytes(b"png")
        return {"n_residues": 2, "n_frames": 2}

    monkeypatch.setattr(dispatcher, "render_map", fake_render_map)
    dispatcher.run_job(
        "matrix2map",
        {"csv_path": "results/job-average/average.csv", "title": "Average", "cmap": 0},
        session_id,
        "job-map",
    )
    assert seen[0]["shape"] == (2, 2)
    assert seen[0]["vmin"] == 0.0
    assert seen[0]["vmax"] == 7.0

    dispatcher.run_job(
        "matrix_subtract",
        {"csv_path_a": paths[0], "csv_path_b": paths[0]},
        session_id,
        "job-difference",
    )
    dispatcher.run_job(
        "matrix2map",
        {
            "csv_path": "results/job-difference/difference.csv",
            "title": "Difference",
            "cmap": 1,
            "vmin": -7,
            "vmax": 7,
        },
        session_id,
        "job-diff-map",
    )
    assert seen[1]["cmap"] == 1
    assert seen[1]["vmin"] == -7.0
    assert seen[1]["vmax"] == 7.0
