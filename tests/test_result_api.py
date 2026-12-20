"""Public job JSON. No worker and no spawned process."""

import json

from flask import request
from werkzeug.routing import Rule

from app import config, db, jobs, sessions
from app.result_view import build_result

_SESSION = "ab" * 16


def _ready():
    db.init_db()


def _stamp(job_id: str, created_at: str) -> None:
    conn = db.get_connection()
    try:
        conn.execute(
            "UPDATE jobs SET created_at = ? WHERE id = ?",
            (created_at, job_id),
        )
        conn.commit()
    finally:
        conn.close()


def test_build_result_for_a_finished_job_lists_files_and_hides_the_row():
    _ready()
    job_id = jobs.create_job(
        _SESSION,
        "matrix2map",
        {"csv_path": f"uploads/{'a' * 32}_matrix.csv", "title": "Map"},
    )
    jobs.mark_finished(job_id, ["map.png", "missing.csv"], {"secret": "hidden"})
    folder = config.SESSIONS_DIR / _SESSION / "results" / job_id
    folder.mkdir(parents=True)
    (folder / "map.png").write_bytes(b"png")
    token = jobs.get_job(job_id)["token"]
    body = build_result(token)
    assert body["status"] == "finished"
    assert body["function"] == "matrix2map"
    assert body["jobs_ahead"] is None
    assert body["params"] == {"source": "matrix.csv"}
    assert body["outputs"] == [{"id": "map.png", "label": "map.png", "size_bytes": 3}]
    assert "error_message" not in body
    assert "error_code" not in body
    assert "reference_id" not in body
    assert "session_id" not in body
    raw = json.dumps(body)
    assert "uploads/" not in raw
    assert "results/" not in raw
    assert job_id not in raw
    assert _SESSION not in raw
    assert "hidden" not in raw
    assert {"label": "Title", "value": "Map"} in body["params_summary"]
    assert body["render"] == {
        "latest_status": None,
        "latest_revision": None,
        "last_good_revision": None,
    }


def test_build_result_counts_queued_jobs_in_claim_order():
    _ready()
    running = jobs.create_job(_SESSION, "matrix2map", {})
    jobs.claim_next_job()
    finished = jobs.create_job(_SESSION, "matrix2map", {})
    jobs.claim_next_job()
    jobs.mark_finished(finished, ["map.png"], {})
    earlier = jobs.create_job(_SESSION, "matrix2map", {})
    also_earlier = jobs.create_job(_SESSION, "matrix2map", {})
    subject = jobs.create_job(_SESSION, "matrix2map", {})
    later = jobs.create_job(_SESSION, "matrix2map", {})
    _stamp(running, "2026-01-01T00:00:00+00:00")
    _stamp(finished, "2026-01-06T00:00:00+00:00")
    _stamp(earlier, "2026-01-02T00:00:00+00:00")
    _stamp(also_earlier, "2026-01-03T00:00:00+00:00")
    _stamp(subject, "2026-01-04T00:00:00+00:00")
    _stamp(later, "2026-01-05T00:00:00+00:00")
    assert build_result(jobs.get_job(subject)["token"])["jobs_ahead"] == 2
    assert build_result(jobs.get_job(later)["token"])["jobs_ahead"] == 3
    assert build_result(jobs.get_job(running)["token"])["jobs_ahead"] is None
    assert build_result(jobs.get_job(finished)["token"])["jobs_ahead"] is None


def test_build_result_shows_the_reference_id_only_when_the_job_failed():
    _ready()
    cases = (
        ("failed", None, "The job stopped unexpectedly."),
        ("timeout", None, "The job took longer than 1 minute and was stopped."),
        ("interrupted", "stop", "The server stopped while this job was running. Please run it again."),
    )
    for status, code, message in cases:
        job_id = jobs.create_job(_SESSION, "matrix2map", {})
        jobs.mark_ended(job_id, status, message, error_code=code)
        body = build_result(jobs.get_job(job_id)["token"])
        assert body["status"] == status
        assert body["error_message"] == message
        assert body["error_code"] == code
        assert body["reference_id"] == job_id
        assert body["jobs_ahead"] is None
        assert "outputs" not in body
    finished = jobs.create_job(_SESSION, "matrix2map", {})
    jobs.mark_finished(finished, [], {})
    done = build_result(jobs.get_job(finished)["token"])
    assert done["status"] == "finished"
    assert "error_message" not in done
    assert "error_code" not in done
    assert "reference_id" not in done


def test_build_result_expired_and_tombstoned_return_only_expired():
    _ready()
    assert build_result("abc") is None
    assert build_result(None) is None
    expired_id = jobs.create_job(
        _SESSION,
        "matrix2map",
        {},
        expires_at="2000-01-01T00:00:00+00:00",
    )
    expired = build_result(jobs.get_job(expired_id)["token"])
    assert expired == {"status": "expired", "outputs": []}
    live_id = jobs.create_job(_SESSION, "matrix2map", {})
    live = jobs.get_job(live_id)
    jobs.add_tombstone(live["token"], live["expires_at"])
    assert build_result(live["token"]) == {"status": "expired", "outputs": []}


def test_a_finished_job_exposes_only_residue_and_frame_counts():
    _ready()
    kept = jobs.create_job(_SESSION, "preprocess", {})
    jobs.mark_finished(
        kept,
        ["matrix.csv"],
        {"n_residues": 10, "n_frames": 5, "other": "x", "molecule": "protein"},
    )
    body = build_result(jobs.get_job(kept)["token"])
    assert body["metadata"] == {"n_residues": 10, "n_frames": 5}

    dropped = jobs.create_job(_SESSION, "preprocess", {})
    jobs.mark_finished(
        dropped,
        ["matrix.csv"],
        {"n_residues": True, "n_frames": "5"},
    )
    assert "metadata" not in build_result(jobs.get_job(dropped)["token"])

    empty = jobs.create_job(_SESSION, "matrix2map", {})
    jobs.mark_finished(empty, [], {})
    assert "metadata" not in build_result(jobs.get_job(empty)["token"])


def test_unfinished_and_expired_jobs_have_no_metadata():
    _ready()
    running = jobs.create_job(_SESSION, "preprocess", {})
    jobs.claim_next_job()
    assert "metadata" not in build_result(jobs.get_job(running)["token"])

    queued = jobs.create_job(_SESSION, "preprocess", {})
    assert "metadata" not in build_result(jobs.get_job(queued)["token"])

    failed = jobs.create_job(_SESSION, "preprocess", {})
    jobs.mark_finished(failed, ["matrix.csv"], {"n_residues": 10, "n_frames": 5})
    jobs.mark_ended(failed, "failed", "ended")
    assert "metadata" not in build_result(jobs.get_job(failed)["token"])

    expired = jobs.create_job(
        _SESSION, "preprocess", {}, expires_at="2000-01-01T00:00:00+00:00"
    )
    jobs.mark_finished(expired, ["matrix.csv"], {"n_residues": 10, "n_frames": 5})
    expired_body = build_result(jobs.get_job(expired)["token"])
    assert expired_body == {
        "status": "expired",
        "outputs": [],
    }
    assert "params_summary" not in expired_body


def test_get_by_token_returns_the_public_job():
    from app import create_app

    _ready()
    job_id = jobs.create_job(_SESSION, "matrix2map", {"csv_path": "uploads/matrix.csv"})
    jobs.mark_finished(job_id, ["map.png"], {})
    folder = config.SESSIONS_DIR / _SESSION / "results" / job_id
    folder.mkdir(parents=True)
    (folder / "map.png").write_bytes(b"png")
    token = jobs.get_job(job_id)["token"]
    client = create_app().test_client()
    response = client.get(f"/api/jobs/{token}")
    assert response.status_code == 200
    body = response.get_json()
    assert body["status"] == "finished"
    assert body["outputs"] == [{"id": "map.png", "label": "map.png", "size_bytes": 3}]
    assert "session_id" not in body


def test_unknown_malformed_and_foreign_hex_share_one_not_found_body():
    from app import create_app

    _ready()
    app = create_app()
    owner = app.test_client()
    owner.get("/")
    with owner.session_transaction() as flask_session:
        session_id = flask_session["sid"]
    job_id = jobs.create_job(session_id, "matrix2map", {})
    other = app.test_client()
    other.get("/")
    unknown = other.get("/api/jobs/" + ("B" * 43))
    junk = other.get("/api/jobs/abc")
    foreign = other.get(f"/api/jobs/{job_id}")
    assert unknown.status_code == 404
    assert junk.status_code == 404
    assert foreign.status_code == 404
    assert unknown.get_data() == junk.get_data() == foreign.get_data()
    assert unknown.get_json() == {"error": "Job not found."}


def test_creating_a_job_returns_its_token():
    from app import create_app

    _ready()
    client = create_app().test_client()
    client.get("/")
    with client.session_transaction() as flask_session:
        session_id = flask_session["sid"]
    from app import sessions

    uploads = sessions.session_dir(session_id) / "uploads"
    (uploads / "matrix.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    response = client.post("/api/jobs", json={
        "function": "matrix2map",
        "params": {"csv_path": "uploads/matrix.csv"},
    })
    assert response.status_code == 200
    body = response.get_json()
    assert body["status"] == "queued"
    assert len(body["job_id"]) == 32
    assert jobs.is_token(body["token"])
    assert jobs.get_job_by_token(body["token"])["id"] == body["job_id"]


def test_the_old_sample_endpoint_is_gone():
    from app import create_app

    _ready()
    client = create_app().test_client()
    client.get("/")
    response = client.post("/api/sample")
    assert response.status_code == 404


def test_is_token_request_treats_every_job_status_as_a_token():
    from app import create_app

    _ready()
    app = create_app()
    seen = {}

    @app.before_request
    def record():
        seen[request.path] = sessions.is_token_request()

    client = app.test_client()
    client.get("/api/jobs/" + ("A" * 43))
    client.get("/api/jobs/abc")
    client.get("/api/jobs/" + ("ab" * 16))
    client.get("/")
    assert seen["/api/jobs/" + ("A" * 43)] is True
    assert seen["/api/jobs/abc"] is True
    assert seen["/api/jobs/" + ("ab" * 16)] is True
    assert seen["/"] is False

    with app.test_request_context("/"):
        request.url_rule = Rule("/api/jobs/<job_id>", endpoint="api.job_status")
        request.view_args = None
        assert sessions.is_token_request() is True
        request.view_args = {}
        assert sessions.is_token_request() is True


def _token_paths():
    finished = jobs.create_job(_SESSION, "matrix2map", {})
    jobs.mark_finished(finished, [], {})
    expired = jobs.create_job(
        _SESSION, "matrix2map", {}, expires_at="2000-01-01T00:00:00+00:00"
    )
    return (
        ("/api/jobs/" + jobs.get_job(finished)["token"], 200),
        ("/api/jobs/" + jobs.get_job(expired)["token"], 200),
        ("/api/jobs/" + ("C" * 43), 404),
        ("/api/jobs/abc", 404),
    )


def test_token_requests_set_no_cookie_even_when_one_is_already_stored():
    from app import create_app

    _ready()
    app = create_app()
    paths = _token_paths()
    fresh = app.test_client()
    warmed = app.test_client()
    assert warmed.get("/").headers.getlist("Set-Cookie")
    for path, status in paths:
        for client in (fresh, warmed):
            response = client.get(path)
            assert response.status_code == status
            assert response.headers.getlist("Set-Cookie") == []


def test_pages_still_refresh_the_cookie_and_a_hex_job_url_does_not():
    from app import create_app

    _ready()
    app = create_app()
    client = app.test_client()
    assert client.get("/").headers.getlist("Set-Cookie")
    assert client.get("/").headers.getlist("Set-Cookie")
    owner = app.test_client()
    owner.get("/")
    with owner.session_transaction() as flask_session:
        session_id = flask_session["sid"]
    job_id = jobs.create_job(session_id, "matrix2map", {})
    other = app.test_client()
    other.get("/")
    foreign = other.get(f"/api/jobs/{job_id}")
    assert foreign.status_code == 404
    assert foreign.headers.getlist("Set-Cookie") == []
    assert foreign.headers["X-Robots-Tag"] == "noindex, nofollow"


def test_a_token_request_does_not_create_or_touch_last_seen():
    from app import create_app

    _ready()
    app = create_app()
    token = jobs.get_job(jobs.create_job(_SESSION, "matrix2map", {}))["token"]
    app.test_client().get("/api/jobs/" + token)
    assert list(config.SESSIONS_DIR.iterdir()) == []
    client = app.test_client()
    client.get("/")
    with client.session_transaction() as flask_session:
        session_id = flask_session["sid"]
    folder = config.SESSIONS_DIR / session_id
    folder.mkdir()
    client.get("/")
    client.get("/api/jobs/" + token)
    assert not (folder / ".last_seen").exists()


def test_token_responses_carry_the_privacy_headers():
    from app import create_app

    _ready()
    app = create_app()
    client = app.test_client()
    misses = []
    for path, status in _token_paths():
        response = client.get(path)
        assert response.status_code == status
        assert response.headers["X-Robots-Tag"] == "noindex, nofollow"
        assert response.headers["Referrer-Policy"] == "no-referrer"
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers.getlist("Set-Cookie") == []
        if status == 404:
            misses.append(response.get_data())
    assert misses[0] == misses[1]
    assert client.get("/").headers.get("X-Robots-Tag") is None
    owner = app.test_client()
    owner.get("/")
    with owner.session_transaction() as flask_session:
        session_id = flask_session["sid"]
    job_id = jobs.create_job(session_id, "matrix2map", {})
    foreign = app.test_client()
    foreign.get("/")
    denied = foreign.get(f"/api/jobs/{job_id}")
    assert denied.status_code == 404
    assert denied.headers["X-Robots-Tag"] == "noindex, nofollow"
    assert denied.headers.getlist("Set-Cookie") == []


def test_a_trailing_slash_on_a_token_url_sets_no_cookie():
    import os

    from app import create_app

    _ready()
    app = create_app()
    job_id = jobs.create_job(_SESSION, "matrix2map", {})
    token = jobs.get_job(job_id)["token"]
    warmed = app.test_client()
    warmed.get("/")
    with warmed.session_transaction() as flask_session:
        session_id = flask_session["sid"]
    folder = config.SESSIONS_DIR / session_id
    folder.mkdir()
    marker = folder / ".last_seen"
    marker.write_text("old", encoding="utf-8")
    previous = marker.stat().st_mtime - 3600
    os.utime(marker, (previous, previous))
    stamped = marker.stat().st_mtime
    fresh = app.test_client()
    cases = (
        (f"/api/jobs/{token}/", 200),
        ("/api/jobs/" + ("A" * 43) + "/", 404),
        ("/api/jobs/abc/", 404),
    )
    for client in (fresh, warmed):
        for path, status in cases:
            response = client.get(path, follow_redirects=False)
            assert response.status_code == status
            assert response.headers.getlist("Set-Cookie") == []
            assert response.headers["X-Robots-Tag"] == "noindex, nofollow"
            assert response.headers["Referrer-Policy"] == "no-referrer"
            assert response.headers["Cache-Control"] == "no-store"
            assert marker.stat().st_mtime == stamped
    hex_response = warmed.get("/api/jobs/" + ("ab" * 16) + "/", follow_redirects=False)
    assert hex_response.status_code == 404
    assert hex_response.get_json() == {"error": "Job not found."}
    assert hex_response.headers.getlist("Set-Cookie") == []
    assert hex_response.headers["X-Robots-Tag"] == "noindex, nofollow"


def _summary(token):
    body = build_result(token)
    return {row["label"]: row["value"] for row in body["params_summary"]}


def _assert_summary_is_public(job_id, token):
    raw = json.dumps(build_result(token)["params_summary"])
    assert "uploads/" not in raw
    assert "results/" not in raw
    assert "csv_from_job" not in raw
    assert job_id not in raw
    assert _SESSION not in raw


def test_params_summary_covers_each_function_and_hides_paths():
    _ready()
    prefix = "a" * 32
    cases = (
        (
            "preprocess",
            {
                "topology_path": f"uploads/{prefix}_top.pdb",
                "trajectory_path": f"uploads/{prefix}_run.dcd",
                "molecule": "dna",
                "stride": 2,
            },
            {
                "Analysis": "Preprocessing",
                "Molecule": "DNA",
                "Stride": "2",
                "Topology": "top.pdb",
                "Trajectory": "run.dcd",
            },
        ),
        (
            "matrix2map",
            {
                "csv_path": f"uploads/{prefix}_matrix.csv",
                "cmap": 1,
                "vmin": -2,
                "vmax": 2,
                "aspect": 1,
                "x_major": 10,
                "title": "Map",
            },
            {
                "Analysis": "Trajectory map",
                "Source": "matrix.csv",
                "Colormap": "seismic",
                "Value range": "-2 to 2",
                "Aspect": "square",
                "X major": "10",
                "X minor": "auto",
                "Title": "Map",
            },
        ),
        (
            "shift",
            {
                "csv_path": f"uploads/{prefix}_matrix.csv",
                "res1": 4,
                "res2": 4,
                "time1": 2,
                "time2": 8,
                "roll_avg": 0,
                "y_max": 3,
                "dpi": 150,
            },
            {
                "Analysis": "Shift graph",
                "Residues": "4",
                "Frames": "2–8",
                "Rolling average": "off",
                "Y range": "0 to 3",
                "Color": "black",
                "DPI": "150",
            },
        ),
        (
            "shift2graph",
            {
                "shift_csv_path": "results/oldjob/shift.csv",
                "res1": 4,
                "res2": 5,
                "time1": 2,
                "time2": 8,
                "title": "Old graph",
                "label": "res 4-5",
            },
            {
                "Analysis": "Shift graph",
                "Source": "shift.csv",
                "Residues": "4–5",
                "Frames": "2–8",
                "Title": "Old graph",
                "Label": "res 4-5",
            },
        ),
        (
            "matrix_average",
            {
                "csv_paths": [
                    f"uploads/{prefix}_one.csv",
                    f"uploads/{prefix}_two.csv",
                ],
            },
            {"Analysis": "Average", "Matrices": "2"},
        ),
        (
            "matrix_subtract",
            {
                "csv_path_a": f"uploads/{prefix}_left.csv",
                "csv_path_b": f"uploads/{prefix}_right.csv",
            },
            {"Analysis": "Difference", "Matrix A": "left.csv", "Matrix B": "right.csv"},
        ),
    )
    for function, params, expected in cases:
        job_id = jobs.create_job(_SESSION, function, params)
        token = jobs.get_job(job_id)["token"]
        summary = _summary(token)
        for label, value in expected.items():
            assert summary[label] == value
        if function == "matrix_average":
            values = [row["value"] for row in build_result(token)["params_summary"]]
            assert "one.csv" in values
            assert "two.csv" in values
        if function == "preprocess":
            assert summary["Source"] == "run.dcd"
        _assert_summary_is_public(job_id, token)

    single = jobs.create_job(
        _SESSION,
        "preprocess",
        {
            "topology_path": f"uploads/{prefix}_solo.pdb",
            "trajectory_path": f"uploads/{prefix}_solo.pdb",
            "molecule": "protein",
        },
    )
    single_summary = _summary(jobs.get_job(single)["token"])
    assert single_summary["Molecule"] == "Protein"
    assert single_summary["Stride"] == "1"
    assert "Trajectory" not in single_summary


def test_params_summary_is_on_every_live_status():
    _ready()
    running = jobs.create_job(_SESSION, "shift", {"res1": 1, "res2": 2, "time1": 2, "time2": 4})
    jobs.claim_next_job()
    queued = jobs.create_job(_SESSION, "shift", {"res1": 1, "res2": 2, "time1": 2, "time2": 4})
    failed = jobs.create_job(_SESSION, "shift", {"res1": 1, "res2": 2, "time1": 2, "time2": 4})
    jobs.mark_failed(failed, "ended")
    finished = jobs.create_job(_SESSION, "shift", {"res1": 1, "res2": 2, "time1": 2, "time2": 4})
    jobs.mark_finished(finished, ["graph.png"], {})
    for job_id, status in (
        (queued, "queued"),
        (running, "running"),
        (failed, "failed"),
        (finished, "finished"),
    ):
        body = build_result(jobs.get_job(job_id)["token"])
        assert body["status"] == status
        assert body["params_summary"][0] == {"label": "Analysis", "value": "Shift graph"}


def test_params_summary_follows_the_render_the_page_shows():
    from app import renders

    _ready()
    job_id = jobs.create_job(
        _SESSION,
        "matrix2map",
        {"csv_path": "uploads/matrix.csv", "title": "Old", "cmap": 0},
    )
    jobs.mark_finished(job_id, ["map.png"], {})
    token = jobs.get_job(job_id)["token"]
    renders.request_render(job_id, {"title": "Queued", "cmap": 2})
    assert _summary(token)["Title"] == "Queued"
    assert _summary(token)["Colormap"] == "viridis capped"
    claimed = renders.claim_next_render()
    renders.mark_render_finished(claimed["id"], ["map.png"])
    assert _summary(token)["Title"] == "Queued"

    shift_id = jobs.create_job(
        _SESSION,
        "shift",
        {
            "csv_path": "uploads/matrix.csv",
            "res1": 1,
            "res2": 2,
            "time1": 2,
            "time2": 6,
            "title": "First",
        },
    )
    jobs.mark_finished(shift_id, ["graph.png"], {})
    renders.request_render(shift_id, {"title": "Redraw", "time2": 9})
    shift_token = jobs.get_job(shift_id)["token"]
    assert _summary(shift_token)["Title"] == "Redraw"
    assert _summary(shift_token)["Frames"] == "2–9"


def test_params_summary_for_a_child_names_the_parent_file():
    _ready()
    parent = jobs.create_job(
        _SESSION,
        "preprocess",
        {
            "topology_path": "uploads/top.pdb",
            "trajectory_path": "uploads/run.dcd",
            "molecule": "protein",
        },
    )
    jobs.mark_finished(parent, ["matrix.csv"], {})
    child = jobs.create_job(
        _SESSION,
        "matrix2map",
        {"csv_from_job": parent, "title": "Child"},
        parent_job_id=parent,
    )
    token = jobs.get_job(child)["token"]
    summary = _summary(token)
    assert summary["Source"] == "run.dcd"
    assert summary["Title"] == "Child"
    _assert_summary_is_public(child, token)
    assert parent not in json.dumps(build_result(token)["params_summary"])


def test_params_summary_tolerates_broken_stored_params():
    _ready()
    job_id = jobs.create_job(
        _SESSION,
        "preprocess",
        {"molecule": ["protein"], "stride": {"n": 1}, "topology_path": 12},
    )
    body = build_result(jobs.get_job(job_id)["token"])
    assert body["params_summary"][0]["label"] == "Analysis"
    summary = {row["label"]: row["value"] for row in body["params_summary"]}
    assert summary["Stride"] == "1"
    assert "Molecule" not in summary
    assert "Topology" not in summary
