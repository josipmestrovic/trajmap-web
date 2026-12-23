"""A map or a shift can read the CSV of a finished preprocess, average, or difference job.

The child may sit in another session. csv_from_job is that job's id.
A path sent beside it is not used.
"""

from pathlib import Path

import pytest

from app.core.errors import TrajMapError

PARENT_SESSION = "ab" * 16
CHILD_SESSION = "cd" * 16
MATRIX = "a,b,c,d\n1,2,3,4\n5,6,7,8\n9,10,11,12\n"
SOURCE = "The source matrix is not available."


def _ready():
    from app import db

    db.init_db()


def _parent_matrix(
    session_id=PARENT_SESSION,
    *,
    function="preprocess",
    outputs=None,
    status="finished",
    expires_at=None,
):
    """A preprocess row and its matrix.csv. status other than finished skips mark_finished."""
    from app import config, jobs

    _ready()
    kwargs = {}
    if expires_at is not None:
        kwargs["expires_at"] = expires_at
    job_id = jobs.create_job(
        session_id,
        function,
        {"trajectory_path": "uploads/" + ("ef" * 16) + "_run.dcd"},
        **kwargs,
    )
    folder = config.SESSIONS_DIR / session_id / "results" / job_id
    folder.mkdir(parents=True)
    (folder / "matrix.csv").write_text(MATRIX, encoding="utf-8")
    if status == "finished":
        jobs.mark_finished(job_id, outputs if outputs is not None else ["matrix.csv"], {})
    return job_id


def _shift_params(parent_id):
    return {
        "csv_from_job": parent_id,
        "res1": 1,
        "res2": 1,
        "time1": 2,
        "time2": 3,
        "title": "Shift",
        "label": "region",
    }


def test_a_map_reads_the_parent_matrix_from_another_session(monkeypatch):
    from app.core import dispatcher

    parent_id = _parent_matrix()
    seen = []

    def fake_render_map(matrix, out_png, title, **kwargs):
        seen.append(matrix.iloc[0, 0])
        Path(out_png).write_bytes(b"png")
        return {"n_residues": 3, "n_frames": 4}

    monkeypatch.setattr(dispatcher, "render_map", fake_render_map)
    result = dispatcher.run_job(
        "matrix2map",
        {"csv_from_job": parent_id, "csv_path": "uploads/not-the-matrix.csv", "title": "Map"},
        CHILD_SESSION,
        "job-map",
    )
    from app import config

    written = config.SESSIONS_DIR / CHILD_SESSION / "results" / "job-map" / "map.png"
    assert result["outputs"] == ["map.png"]
    assert written.is_file()
    assert seen == [1]


def test_a_shift_reads_the_parent_matrix_and_writes_both_files():
    from app import config
    from app.core import dispatcher

    parent_id = _parent_matrix()
    result = dispatcher.run_job(
        "shift",
        _shift_params(parent_id),
        CHILD_SESSION,
        "job-shift",
    )
    folder = config.SESSIONS_DIR / CHILD_SESSION / "results" / "job-shift"
    assert result["outputs"] == ["shift.csv", "graph.png"]
    assert (folder / "shift.csv").is_file()
    assert (folder / "graph.png").stat().st_size > 0


def test_a_parent_past_expiry_still_supplies_the_matrix():
    from app import db, jobs
    from app.core import dispatcher

    parent_id = _parent_matrix()
    conn = db.get_connection()
    try:
        conn.execute(
            "UPDATE jobs SET expires_at = ? WHERE id = ?",
            ("1999-01-01T00:00:00+00:00", parent_id),
        )
        conn.commit()
    finally:
        conn.close()
    assert jobs.get_job(parent_id)["status"] == "finished"
    result = dispatcher.run_job("shift", _shift_params(parent_id), CHILD_SESSION, "job-late")
    assert result["outputs"] == ["shift.csv", "graph.png"]


@pytest.mark.parametrize(
    "setup",
    ["missing", "not-preprocess", "still-queued", "no-output-name", "file-gone"],
)
def test_a_bad_parent_does_not_fall_back_to_csv_path(setup):
    from app import config
    from app.core import dispatcher

    if setup == "missing":
        _ready()
        parent_id = "ab" * 16
    elif setup == "not-preprocess":
        parent_id = _parent_matrix(function="matrix2map")
    elif setup == "still-queued":
        parent_id = _parent_matrix(status="queued")
    elif setup == "no-output-name":
        parent_id = _parent_matrix(outputs=["other.csv"])
    else:
        parent_id = _parent_matrix()
        folder = config.SESSIONS_DIR / PARENT_SESSION / "results" / parent_id
        (folder / "matrix.csv").unlink()

    uploads = config.SESSIONS_DIR / CHILD_SESSION / "uploads"
    uploads.mkdir(parents=True)
    (uploads / "decoy.csv").write_text(MATRIX, encoding="utf-8")
    with pytest.raises(TrajMapError, match=SOURCE):
        dispatcher.run_job(
            "matrix2map",
            {"csv_from_job": parent_id, "csv_path": "uploads/decoy.csv"},
            CHILD_SESSION,
            "job-bad",
        )
    assert not (config.SESSIONS_DIR / CHILD_SESSION / "results" / "job-bad" / "map.png").exists()


def test_a_non_string_parent_id_is_not_a_path():
    from app.core import dispatcher

    _ready()
    with pytest.raises(TrajMapError, match=SOURCE):
        dispatcher.run_job(
            "shift",
            {"csv_from_job": 12, "csv_path": "uploads/decoy.csv", "res1": 1, "res2": 1, "time1": 2, "time2": 2},
            CHILD_SESSION,
            "job-type",
        )


def test_a_matrix_symlink_outside_the_parent_folder_is_rejected():
    from app import config
    from app.core import dispatcher

    parent_id = _parent_matrix()
    folder = config.SESSIONS_DIR / PARENT_SESSION / "results" / parent_id
    outside = config.DATA_DIR / "outside.csv"
    outside.write_text(MATRIX, encoding="utf-8")
    matrix = folder / "matrix.csv"
    matrix.unlink()
    try:
        matrix.symlink_to(outside)
    except OSError:
        pytest.skip("this account cannot create a symlink")
    with pytest.raises(TrajMapError, match=SOURCE):
        dispatcher.run_job(
            "matrix2map",
            {"csv_from_job": parent_id},
            CHILD_SESSION,
            "job-link",
        )


EXPIRY = "2031-06-01T00:00:00+00:00"


def _caller():
    from app import create_app

    client = create_app().test_client()
    client.get("/")
    with client.session_transaction() as sess:
        return client, sess["sid"]


def _assert_missing(response):
    assert response.status_code == 404
    assert response.get_json() == {"error": "Job not found."}


def test_a_child_copies_the_parent_expiry_and_blocks_a_second_one():
    from app import jobs

    parent_id = _parent_matrix(expires_at=EXPIRY)
    parent = jobs.get_job(parent_id)
    client, caller = _caller()
    created = client.post("/api/jobs", json={
        "function": "matrix2map",
        "from_token": parent["token"],
        "params": {"title": "From parent"},
    })
    assert created.status_code == 200
    body = created.get_json()
    child = jobs.get_job(body["job_id"])
    assert child["parent_job_id"] == parent_id
    assert child["expires_at"] == EXPIRY
    assert child["session_id"] == caller
    assert child["session_id"] != PARENT_SESSION
    assert child["params"] == {"title": "From parent", "csv_from_job": parent_id}
    assert parent["token"] not in str(child["params"])

    again = client.post("/api/jobs", json={
        "function": "matrix2map",
        "from_token": parent["token"],
        "params": {"title": "Again"},
    })
    assert again.status_code == 409
    assert again.get_json() == {
        "error": "A continuation for this result already exists.",
        "token": body["token"],
    }

    jobs.mark_failed(body["job_id"], "stopped")
    replacement = client.post("/api/jobs", json={
        "function": "matrix2map",
        "from_token": parent["token"],
        "params": {"title": "Replacement"},
    })
    assert replacement.status_code == 200
    assert replacement.get_json()["token"] != body["token"]


def test_a_map_child_and_a_shift_child_are_both_allowed():
    from app import jobs

    parent_id = _parent_matrix(expires_at=EXPIRY)
    token = jobs.get_job(parent_id)["token"]
    client, _caller_id = _caller()
    shift_params = {
        "res1": 1,
        "res2": 1,
        "time1": 2,
        "time2": 3,
        "title": "Shift graph",
        "label": "region",
        "roll_avg": 0,
        "color": "black",
    }
    mapped = client.post("/api/jobs", json={
        "function": "matrix2map",
        "from_token": token,
        "params": {"title": "Map"},
    })
    shifted = client.post("/api/jobs", json={
        "function": "shift",
        "from_token": token,
        "params": shift_params,
    })
    assert mapped.status_code == 200
    assert shifted.status_code == 200
    stored = jobs.get_job(shifted.get_json()["job_id"])["params"]
    assert stored["csv_from_job"] == parent_id
    assert stored["res1"] == 1
    assert stored["label"] == "region"
    assert "results/" not in str(stored)


def test_a_bad_parent_token_is_the_same_404():
    from app import jobs

    client, _caller_id = _caller()
    unknown = client.post("/api/jobs", json={
        "function": "matrix2map",
        "from_token": "A" * 43,
        "params": {},
    })
    _assert_missing(unknown)

    queued = _parent_matrix(status="queued")
    _assert_missing(client.post("/api/jobs", json={
        "function": "shift",
        "from_token": jobs.get_job(queued)["token"],
        "params": {},
    }))

    other = _parent_matrix(function="matrix2map")
    _assert_missing(client.post("/api/jobs", json={
        "function": "shift",
        "from_token": jobs.get_job(other)["token"],
        "params": {},
    }))

    nameless = _parent_matrix(outputs=["other.csv"])
    _assert_missing(client.post("/api/jobs", json={
        "function": "matrix2map",
        "from_token": jobs.get_job(nameless)["token"],
        "params": {},
    }))

    expired = _parent_matrix(expires_at="1999-01-01T00:00:00+00:00")
    _assert_missing(client.post("/api/jobs", json={
        "function": "matrix2map",
        "from_token": jobs.get_job(expired)["token"],
        "params": {},
    }))
    assert jobs.effective_status(jobs.get_job(expired)) == "expired"


def test_from_token_rejects_the_wrong_function_and_a_client_path():
    from app import jobs

    parent_id = _parent_matrix()
    token = jobs.get_job(parent_id)["token"]
    client, caller = _caller()
    from app import sessions

    uploads = sessions.session_dir(caller) / "uploads"
    (uploads / "matrix.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    wrong = client.post("/api/jobs", json={
        "function": "preprocess",
        "from_token": token,
        "params": {"topology_path": "uploads/a.pdb", "trajectory_path": "uploads/a.pdb"},
    })
    assert wrong.status_code == 400

    with_path = client.post("/api/jobs", json={
        "function": "matrix2map",
        "from_token": token,
        "params": {"csv_path": "uploads/matrix.csv"},
    })
    assert with_path.status_code == 400

    named = client.post("/api/jobs", json={
        "function": "shift",
        "from_token": token,
        "params": {"csv_from_job": parent_id},
    })
    assert named.status_code == 400

    direct = client.post("/api/jobs", json={
        "function": "matrix2map",
        "params": {"csv_from_job": parent_id},
    })
    assert direct.status_code == 400
    assert direct.get_json()["error"] == "csv_from_job is not allowed."

    ordinary = client.post("/api/jobs", json={
        "function": "matrix2map",
        "params": {"csv_path": "uploads/matrix.csv", "title": "Plain"},
    })
    assert ordinary.status_code == 200


def test_a_child_result_names_the_parent_trajectory_and_hides_ids():
    from app import db, jobs

    parent_id = _parent_matrix(expires_at=EXPIRY)
    parent = jobs.get_job(parent_id)
    client, caller = _caller()
    created = client.post("/api/jobs", json={
        "function": "matrix2map",
        "from_token": parent["token"],
        "params": {"title": "Map"},
    })
    child = created.get_json()
    text = client.get("/api/jobs/" + child["token"]).get_data(as_text=True)
    body = client.get("/api/jobs/" + child["token"]).get_json()
    assert body["params"]["source"] == "run.dcd"
    assert body["parent_token"] == parent["token"]
    assert parent_id not in text
    assert child["job_id"] not in text
    assert caller not in text
    assert PARENT_SESSION not in text
    assert "uploads/" not in text
    assert "sessions/" not in text
    assert "results/" not in text

    listed = client.get("/api/jobs/" + parent["token"]).get_json()
    assert listed["continuations"] == {"matrix2map": child["token"]}
    assert "parent_token" not in listed

    jobs.mark_finished(child["job_id"], ["map.png"], {})
    page = client.get("/result/" + child["token"]).get_data(as_text=True)
    assert "Source: run.dcd" in page
    assert parent_id not in page
    assert child["job_id"] not in page

    failed = client.post("/api/jobs", json={
        "function": "shift",
        "from_token": parent["token"],
        "params": {"res1": 1, "res2": 1, "time1": 2, "time2": 3},
    })
    jobs.mark_failed(failed.get_json()["job_id"], "stopped")
    assert "shift" not in client.get("/api/jobs/" + parent["token"]).get_json().get("continuations", {})

    conn = db.get_connection()
    try:
        conn.execute(
            "UPDATE jobs SET expires_at = ? WHERE id = ?",
            ("1999-01-01T00:00:00+00:00", failed.get_json()["job_id"]),
        )
        conn.commit()
    finally:
        conn.close()
    expired = client.get("/api/jobs/" + failed.get_json()["token"]).get_json()
    assert expired == {"status": "expired", "outputs": []}


def test_cleanup_keeps_the_parent_matrix_while_a_child_is_running():
    from datetime import datetime, timezone

    from app import config, db, jobs
    from app.retention import expire_jobs

    past = "1999-01-01T00:00:00+00:00"
    parent_id = _parent_matrix(expires_at=past)
    child_id = jobs.create_job(
        CHILD_SESSION,
        "matrix2map",
        {"csv_from_job": parent_id, "title": "Map"},
        parent_job_id=parent_id,
        expires_at=past,
    )
    conn = db.get_connection()
    try:
        conn.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (child_id,))
        conn.commit()
    finally:
        conn.close()
    now = datetime(2000, 1, 1, tzinfo=timezone.utc)
    matrix = config.SESSIONS_DIR / PARENT_SESSION / "results" / parent_id / "matrix.csv"
    assert expire_jobs(now, dry_run=True) == []
    assert expire_jobs(now) == []
    assert matrix.is_file()
    assert jobs.get_job(parent_id) is not None
    assert jobs.get_job(child_id)["status"] == "running"

    jobs.mark_finished(child_id, ["map.png"], {})
    deleted = set(expire_jobs(now))
    assert deleted == {parent_id, child_id}
    assert jobs.get_job(parent_id) is None
    assert jobs.get_job(child_id) is None
    assert not matrix.exists()


@pytest.mark.parametrize("status", ["queued", "finished"])
def test_cleanup_keeps_the_parent_while_the_child_has_not_expired(status):
    from datetime import datetime, timezone

    from app import config, jobs
    from app.retention import expire_jobs

    parent_id = _parent_matrix(expires_at="1999-01-01T00:00:00+00:00")
    child_id = jobs.create_job(
        CHILD_SESSION,
        "shift",
        {"csv_from_job": parent_id},
        parent_job_id=parent_id,
        expires_at="2099-01-01T00:00:00+00:00",
    )
    if status == "finished":
        jobs.mark_finished(child_id, ["shift.csv", "graph.png"], {})
    now = datetime(2000, 1, 1, tzinfo=timezone.utc)
    matrix = config.SESSIONS_DIR / PARENT_SESSION / "results" / parent_id / "matrix.csv"
    assert expire_jobs(now) == []
    assert matrix.is_file()
    assert jobs.get_job(parent_id) is not None
    assert jobs.get_job(child_id) is not None


def _parent_output(function, filename):
    from app import config, jobs

    _ready()
    job_id = jobs.create_job(PARENT_SESSION, function, {})
    folder = config.SESSIONS_DIR / PARENT_SESSION / "results" / job_id
    folder.mkdir(parents=True)
    (folder / filename).write_text(MATRIX, encoding="utf-8")
    jobs.mark_finished(job_id, [filename], {})
    return job_id


def test_average_and_difference_parents_can_start_a_map():
    from app import jobs

    average_id = _parent_output("matrix_average", "average.csv")
    difference_id = _parent_output("matrix_subtract", "difference.csv")
    client, _caller_id = _caller()
    mapped = client.post("/api/jobs", json={
        "function": "matrix2map",
        "from_token": jobs.get_job(average_id)["token"],
        "params": {"title": "Average map"},
    })
    shifted = client.post("/api/jobs", json={
        "function": "shift",
        "from_token": jobs.get_job(average_id)["token"],
        "params": {
            "res1": 1, "res2": 1, "time1": 2, "time2": 3,
            "title": "Shift", "label": "region", "roll_avg": 0, "color": "black",
        },
    })
    diff_map = client.post("/api/jobs", json={
        "function": "matrix2map",
        "from_token": jobs.get_job(difference_id)["token"],
        "params": {"title": "Difference map", "cmap": 1},
    })
    diff_shift = client.post("/api/jobs", json={
        "function": "shift",
        "from_token": jobs.get_job(difference_id)["token"],
        "params": {
            "res1": 1, "res2": 1, "time1": 2, "time2": 3,
            "title": "Shift", "label": "region", "roll_avg": 0, "color": "black",
        },
    })
    assert mapped.status_code == 200
    assert shifted.status_code == 200
    assert diff_map.status_code == 200
    assert jobs.get_job(mapped.get_json()["job_id"])["params"]["csv_from_job"] == average_id
    assert jobs.get_job(diff_map.get_json()["job_id"])["params"]["csv_from_job"] == difference_id
    assert diff_shift.status_code == 400
