"""Catalog files as job inputs. The files stay in app/sample_data."""

from pathlib import Path

from app.samples import SAMPLE_DIR


def _client():
    from app import create_app, sessions

    app = create_app()
    client = app.test_client()
    client.get("/")
    with client.session_transaction() as flask_session:
        session_id = flask_session["sid"]
    root = sessions.session_dir(session_id)
    return app, client, session_id, root


def _uploads(root: Path) -> list[str]:
    folder = root / "uploads"
    if not folder.is_dir():
        return []
    return sorted(path.name for path in folder.iterdir())


def _run(job_id: str) -> dict:
    from app import jobs
    from app.worker import execute_job

    job = jobs.claim_next_job()
    assert job["id"] == job_id
    execute_job(job)
    return jobs.get_job(job_id)


def test_each_analysis_accepts_sample_ids_and_writes_only_results():
    from app import jobs

    _app, client, session_id, root = _client()
    before = _uploads(root)
    cases = [
        ("preprocess", {
            "topology_path": {"sample": "test_protein"},
            "trajectory_path": {"sample": "test_protein"},
            "molecule": "protein",
            "stride": 1,
        }, "matrix.csv"),
        ("matrix2map", {"csv_path": {"sample": "protein_matrix"}, "title": "Sample"}, "map.png"),
        ("shift", {
            "csv_path": {"sample": "protein_matrix"},
            "res1": 46, "res2": 47, "time1": 2, "time2": 51,
            "roll_avg": 3, "color": "purple",
        }, "graph.png"),
        ("matrix_average", {
            "csv_paths": [
                {"sample": "avg1A"}, {"sample": "avg2A"}, {"sample": "avg3A"},
            ],
            "comparable_confirmed": True,
        }, "average.csv"),
        ("matrix_subtract", {
            "csv_path_a": {"sample": "avg_30223"},
            "csv_path_b": {"sample": "avg_30671"},
            "comparable_confirmed": True,
        }, "difference.csv"),
    ]
    for function, params, output in cases:
        response = client.post("/api/jobs", json={"function": function, "params": params})
        assert response.status_code == 200, response.get_json()
        body = response.get_json()
        job = jobs.get_job(body["job_id"])
        assert job["is_sample"] == 1
        finished = _run(body["job_id"])
        assert finished["status"] == "finished", finished.get("error_message")
        assert output in finished["outputs"]["outputs"]
        result_dir = root / "results" / body["job_id"]
        assert (result_dir / output).is_file()
        assert _uploads(root) == before
    assert (SAMPLE_DIR / "protein_matrix.csv").is_file()


def test_unknown_sample_wrong_role_and_from_token_are_400():
    _app, client, _session_id, _root = _client()
    unknown = client.post("/api/jobs", json={
        "function": "matrix2map",
        "params": {"csv_path": {"sample": "no-such-file"}},
    })
    assert unknown.status_code == 400
    assert unknown.get_json()["fields"]["csv_path"] == "Unknown sample file."
    average = client.post("/api/jobs", json={
        "function": "matrix_average",
        "params": {
            "csv_paths": [{"sample": "avg1A"}, {"sample": "no-such-file"}],
            "comparable_confirmed": True,
        },
    })
    assert average.status_code == 400
    assert average.get_json()["fields"]["csv_paths[1]"] == "Unknown sample file."
    assert "csv_paths" not in average.get_json()["fields"]
    wrong = client.post("/api/jobs", json={
        "function": "matrix2map",
        "params": {"csv_path": {"sample": "test_protein"}},
    })
    assert wrong.status_code == 400
    parent = client.post("/api/jobs", json={
        "function": "preprocess",
        "params": {
            "topology_path": {"sample": "test_protein"},
            "trajectory_path": {"sample": "test_protein"},
            "molecule": "protein",
            "stride": 1,
        },
    })
    assert parent.status_code == 200
    child = client.post("/api/jobs", json={
        "function": "matrix2map",
        "from_token": parent.get_json()["token"],
        "params": {"csv_path": {"sample": "protein_matrix"}},
    })
    assert child.status_code == 400
    assert child.get_json()["error"] == "Do not send a matrix path with from_token."


def test_mixed_average_accepts_an_upload_and_samples():
    _app, client, _session_id, root = _client()
    source = SAMPLE_DIR / "matrices" / "avg1A.csv"
    (root / "uploads" / "avg1A.csv").write_bytes(source.read_bytes())
    response = client.post("/api/jobs", json={
        "function": "matrix_average",
        "params": {
            "csv_paths": ["uploads/avg1A.csv", {"sample": "avg2A"}, {"sample": "avg3A"}],
            "comparable_confirmed": True,
        },
    })
    assert response.status_code == 200, response.get_json()
    from app import jobs

    assert jobs.get_job(response.get_json()["job_id"])["is_sample"] == 1


def test_sample_bytes_count_in_the_job_budget_and_workspace():
    from app import jobs
    from app.limits_watch import workspace_bytes
    from app.validation import check_job_budget, dims_for

    _app, client, session_id, _root = _client()
    params = {"csv_path": {"sample": "protein_matrix"}}
    assert dims_for(session_id, params["csv_path"]) == (60, 50)
    assert check_job_budget("matrix2map", params, session_id) == {}
    response = client.post("/api/jobs", json={"function": "matrix2map", "params": params})
    job = jobs.get_job(response.get_json()["job_id"])
    assert workspace_bytes(job) >= (SAMPLE_DIR / "protein_matrix.csv").stat().st_size


def test_result_page_labels_only_sample_jobs():
    from app import jobs

    _app, client, session_id, root = _client()
    (root / "uploads" / "a.csv").write_bytes((SAMPLE_DIR / "protein_matrix.csv").read_bytes())
    ordinary = client.post("/api/jobs", json={
        "function": "matrix2map",
        "params": {"csv_path": "uploads/a.csv"},
    })
    sample = client.post("/api/jobs", json={
        "function": "matrix2map",
        "params": {"csv_path": {"sample": "protein_matrix"}},
    })
    assert ordinary.status_code == 200 and sample.status_code == 200
    ordinary_token = ordinary.get_json()["token"]
    sample_token = sample.get_json()["token"]
    ordinary_page = client.get("/result/" + ordinary_token).get_data(as_text=True)
    sample_page = client.get("/result/" + sample_token).get_data(as_text=True)
    assert "Sample data" not in ordinary_page
    assert "Sample data" in sample_page
    ordinary_status = client.get("/api/jobs/" + ordinary_token).get_json()
    sample_status = client.get("/api/jobs/" + sample_token).get_json()
    assert ordinary_status["sample_data"] is False
    assert sample_status["sample_data"] is True
    assert jobs.get_job(sample.get_json()["job_id"])["is_sample"] == 1


def test_sample_preload_cancels_an_earlier_upload_and_waits_for_the_cap():
    script = (Path(__file__).resolve().parents[1] / "app" / "static" / "analyze.js").read_text(
        encoding="utf-8"
    )
    fill = script.split("function fillSampleSlot", 1)[1].split("function clearExtraAverageRows", 1)[0]
    assert "cancelUpload(input)" in fill
    average = script.split('analysis === "average"', 1)[1].split('analysis === "difference"', 1)[0]
    assert "await loadAverageCap()" in average
    assert "clearExtraAverageRows()" in average
    assert "averageCap < 3" in average
    path_for = script.split("async function pathFor", 1)[1].split("function resultFileLink", 1)[0]
    assert "sampleSlots.has(input)" in path_for
    assert "sampleFillPending" in script
    assert "Could not load the sample files." in script
    filled = script.split("showSampleBanner(analysis);", 1)[0]
    assert "SAMPLE DATA LOADED" in (Path(__file__).resolve().parents[1] / "app" / "templates" / "analyze.html").read_text(encoding="utf-8")
    assert "await loadAverageCap()" in filled


def test_analyze_sample_query_creates_no_job_or_upload():
    import sqlite3

    from app import config

    _app, client, _session_id, root = _client()
    before_uploads = _uploads(root)
    with sqlite3.connect(config.DB_PATH) as connection:
        before_jobs = connection.execute("select count(*) from jobs").fetchone()[0]
    response = client.get("/analyze?sample=map")
    assert response.status_code == 200
    assert b"Browse samples" in response.data
    with sqlite3.connect(config.DB_PATH) as connection:
        after_jobs = connection.execute("select count(*) from jobs").fetchone()[0]
    assert after_jobs == before_jobs
    assert _uploads(root) == before_uploads


def test_cleanup_leaves_catalog_files_after_a_sample_job_expires():
    import sqlite3
    from datetime import datetime, timedelta, timezone

    from app import config
    from app.retention import run_cleanup

    _app, client, _session_id, _root = _client()
    response = client.post("/api/jobs", json={
        "function": "matrix2map",
        "params": {"csv_path": {"sample": "protein_matrix"}},
    })
    job_id = response.get_json()["job_id"]
    past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
    with sqlite3.connect(config.DB_PATH) as connection:
        connection.execute("UPDATE jobs SET expires_at = ? WHERE id = ?", (past, job_id))
    marker = SAMPLE_DIR / "protein_matrix.csv"
    before = marker.read_bytes()
    run_cleanup()
    assert marker.read_bytes() == before
    assert marker.is_file()
