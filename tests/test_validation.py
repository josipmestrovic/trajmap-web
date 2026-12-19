"""Messages from validate_params match the worker and the core."""

import pandas as pd
import pytest

from app.core.errors import TrajMapError
from app.validation import validate_params


def _message(call):
    with pytest.raises(TrajMapError) as caught:
        call()
    return str(caught.value)


def test_aliases_stay_on_the_dispatcher():
    from app.core.dispatcher import (
        _NICE_STEPS,
        _axis_ticks,
        _finite_number,
        _major_step,
        _map_color_limits,
        _minor_step,
        _whole_number,
    )

    assert _whole_number("4.0", "dpi") == 4
    assert _finite_number("1.5", "x_tick") == 1.5
    assert _major_step(10) in _NICE_STEPS
    assert _minor_step(10) == 5
    assert _axis_ticks({}, "x_major", "x_minor", 10)[0] > 0
    assert _map_color_limits({}, 1) == (-7.0, 7.0)


def test_stride_and_molecule_match_preprocess():
    from app.core.core_adapter import preprocess

    def core_stride():
        preprocess("a", "b", 0, "protein", "c", "d")

    def core_molecule():
        preprocess("a", "b", 1, "rna", "c", "d")

    stride = validate_params("preprocess", {
        "topology_path": "uploads/a.pdb",
        "trajectory_path": "uploads/a.pdb",
        "stride": 0,
        "molecule": "protein",
    })
    molecule = validate_params("preprocess", {
        "topology_path": "uploads/a.pdb",
        "trajectory_path": "uploads/a.pdb",
        "stride": 1,
        "molecule": "rna",
    })
    assert stride["stride"] == _message(core_stride)
    assert molecule["molecule"] == _message(core_molecule)
    assert validate_params("preprocess", {"stride": "no"})["stride"] == (
        "Stride must be a whole number."
    )
    missing = validate_params("preprocess", {})
    assert missing["topology_path"] == "topology_path and trajectory_path are required."


def test_map_messages_match_render_map(tmp_path):
    from app.core.core_adapter import render_map

    matrix = pd.DataFrame([[1.0, 2.0], [3.0, 4.0]])
    base = dict(
        x_major=1, x_minor=1, y_major=1, y_minor=1,
        vmin=0.0, vmax=1.0, cmap=0, aspect=0,
    )

    def core(**overrides):
        values = dict(base)
        values.update(overrides)
        render_map(matrix, str(tmp_path / "map.png"), "", **values)

    params = validate_params("matrix2map", {"csv_path": "uploads/a.csv", "cmap": 5, "vmin": 0, "vmax": 1})
    assert params["cmap"] == _message(lambda: core(cmap=5))
    params = validate_params("matrix2map", {"csv_path": "uploads/a.csv", "cmap": 1, "vmin": 0, "vmax": 1})
    assert params["vmin"] == _message(lambda: core(cmap=1, vmin=0, vmax=1))
    params = validate_params("matrix2map", {"csv_path": "uploads/a.csv", "vmin": 5, "vmax": 1})
    assert params["vmin"] == _message(lambda: core(vmin=5, vmax=1))
    assert params["vmin"] == "vmin must be less than vmax."
    params = validate_params("matrix2map", {"csv_path": "uploads/a.csv", "aspect": 2})
    assert params["aspect"] == _message(lambda: core(aspect=2))
    params = validate_params("matrix2map", {"csv_path": "uploads/a.csv", "x_major": 0})
    assert params["x_major"] == _message(lambda: core(x_major=0))
    params = validate_params("matrix2map", {"csv_path": "uploads/a.csv", "vmin": "no"})
    assert params["vmin"] == "vmin must be a finite number."
    assert "vmax" not in params


def test_shift_messages_match_the_core(tmp_path):
    from app.core.trajmap_core import shift2graph

    series = pd.DataFrame({"frame": [2, 3, 4], "shift": [1.0, 1.0, 1.0]})

    def draw(**extra):
        shift2graph(series, str(tmp_path / "graph.png"), "Shift", "region", **extra)

    params = {
        "csv_path": "uploads/a.csv",
        "res1": 1,
        "res2": 1,
        "time1": 2,
        "time2": 4,
    }
    color = validate_params("shift", {**params, "color": "nope"})
    assert color["color"] == _message(lambda: draw(color="nope"))
    assert not color["color"].endswith(".")
    window = validate_params("shift", {**params, "roll_avg": 3})
    assert window["roll_avg"] == _message(lambda: draw(roll_avg=3))
    step = validate_params("shift", {**params, "y_step": 0})
    assert step["y_step"] == _message(lambda: draw(y_step=0))
    assert validate_params("shift", {**params, "x_tick": "no"})["x_tick"] == (
        "x_tick must be a finite number."
    )
    assert validate_params("shift", {**params, "y_tick": "no"})["y_tick"] == (
        "y_tick must be a finite number."
    )
    assert validate_params("shift", {**params, "dpi": 1.5})["dpi"] == (
        "dpi must be a whole number."
    )
    assert validate_params("shift", {**params, "dpi": 0})["dpi"] == (
        "dpi must be greater than 0."
    )
    assert validate_params("shift", {**params, "dpi": -1})["dpi"] == (
        "dpi must be greater than 0."
    )
    assert validate_params("shift", {**params, "x_tick": 0})["x_tick"] == (
        "x_tick must be greater than 0."
    )
    assert validate_params("shift", {**params, "x_tick": -0.5})["x_tick"] == (
        "x_tick must be greater than 0."
    )
    assert validate_params("shift", {**params, "y_tick": 0})["y_tick"] == (
        "y_tick must be greater than 0."
    )
    assert validate_params("shift", {**params, "y_tick": -1})["y_tick"] == (
        "y_tick must be greater than 0."
    )
    one = validate_params("shift", {**params, "time2": 2, "roll_avg": 5})
    assert "roll_avg" not in one


def test_one_average_matrix_matches_the_core_message():
    from app.core.core_adapter import average

    errors = validate_params("matrix_average", {"csv_paths": ["uploads/a.csv"]})
    assert errors["csv_paths"] == _message(lambda: average([pd.DataFrame([[1]])]))


def test_the_average_cap_is_read_when_the_job_is_checked(monkeypatch):
    from app import config

    monkeypatch.setattr(config, "MAX_AVERAGE_MATRICES", 2)
    paths = [f"uploads/{name}.csv" for name in ("a", "b", "c")]
    errors = validate_params("matrix_average", {"csv_paths": paths})
    assert errors["csv_paths"] == "You can average at most 2 matrices."


def test_submit_and_the_worker_reject_an_average_over_the_cap(monkeypatch):
    import sqlite3

    from app import config
    from app.core import dispatcher

    monkeypatch.setattr(config, "MAX_AVERAGE_MATRICES", 2)
    client, session_id, root = _session_client()
    paths = []
    for name in ("a", "b", "c"):
        (root / "uploads" / f"{name}.csv").write_text("a,b\n1,2\n3,4\n", encoding="utf-8")
        paths.append(f"uploads/{name}.csv")

    def count():
        with sqlite3.connect(config.DB_PATH) as connection:
            return connection.execute("select count(*) from jobs").fetchone()[0]

    before = count()
    response = client.post("/api/jobs", json={
        "function": "matrix_average",
        "params": {"csv_paths": paths},
    })
    assert response.status_code == 422
    assert response.get_json()["error"] == "You can average at most 2 matrices."
    assert count() == before
    with pytest.raises(TrajMapError, match="^You can average at most 2 matrices.$"):
        dispatcher.run_job("matrix_average", {"csv_paths": paths}, session_id, "ab" * 16)
    with pytest.raises(TrajMapError, match="^At least 2 matrices are required for an average.$"):
        dispatcher.run_job(
            "matrix_average",
            {"csv_paths": [paths[0]]},
            session_id,
            "cd" * 16,
        )


def test_a_job_body_that_is_not_an_object_is_rejected():
    from app import create_app

    client = create_app().test_client()
    response = client.post("/api/jobs", json=[1])
    assert response.status_code == 400
    assert response.get_json() == {"error": "Request body must be a JSON object."}


def test_submit_rejects_a_bad_limit_without_storing_a_job():
    import sqlite3

    from app import config, create_app

    client = create_app().test_client()

    def count():
        with sqlite3.connect(config.DB_PATH) as connection:
            return connection.execute("select count(*) from jobs").fetchone()[0]

    before = count()
    response = client.post("/api/jobs", json={
        "function": "matrix2map",
        "params": {"csv_path": "uploads/a.csv", "vmin": 5, "vmax": 1},
    })
    assert response.status_code == 422
    body = response.get_json()
    assert body["error"] == "vmin must be less than vmax."
    assert body["fields"]["vmin"] == body["error"]
    assert count() == before


def _session_client():
    from app import create_app, sessions

    client = create_app().test_client()
    client.get("/")
    with client.session_transaction() as flask_session:
        session_id = flask_session["sid"]
    return client, session_id, sessions.session_dir(session_id)


def test_a_metadata_sidecar_cannot_be_a_job_input():
    client, _session_id, root = _session_client()
    (root / "uploads" / "map.csv.meta.json").write_text("{}\n", encoding="utf-8")
    response = client.post("/api/jobs", json={
        "function": "matrix2map",
        "params": {"csv_path": "uploads/map.csv.meta.json"},
    })
    assert response.status_code == 422
    assert response.get_json()["error"] == "A metadata file cannot be used as a job input."
    assert response.get_json()["fields"]["csv_path"] == "A metadata file cannot be used as a job input."


def _job_count():
    import sqlite3

    from app import config

    with sqlite3.connect(config.DB_PATH) as connection:
        return connection.execute("select count(*) from jobs").fetchone()[0]


def test_too_many_distinct_files_is_422_and_stores_nothing(monkeypatch):
    from app import config

    monkeypatch.setattr(config, "MAX_FILES_PER_JOB", 1)
    client, _session_id, root = _session_client()
    (root / "uploads" / "a.pdb").write_bytes(b"A")
    (root / "uploads" / "b.pdb").write_bytes(b"B")
    before = _job_count()
    response = client.post("/api/jobs", json={
        "function": "preprocess",
        "params": {
            "topology_path": "uploads/a.pdb",
            "trajectory_path": "uploads/b.pdb",
            "stride": 1,
            "molecule": "protein",
        },
    })
    assert response.status_code == 422
    body = response.get_json()
    assert body["error"] == "This job uses 2 files. The maximum is 1."
    assert body["fields"]["topology_path"] == body["error"]
    assert body["fields"]["trajectory_path"] == body["error"]
    assert _job_count() == before


def test_a_reused_path_counts_once(monkeypatch):
    from app import config

    monkeypatch.setattr(config, "MAX_FILES_PER_JOB", 1)
    client, _session_id, root = _session_client()
    (root / "uploads" / "a.pdb").write_bytes(b"A")
    response = client.post("/api/jobs", json={
        "function": "preprocess",
        "params": {
            "topology_path": "uploads/a.pdb",
            "trajectory_path": "uploads/a.pdb",
            "stride": 1,
            "molecule": "protein",
        },
    })
    assert response.status_code == 200


def test_a_job_over_the_input_total_is_422(monkeypatch):
    from app import config

    client, _session_id, root = _session_client()
    monkeypatch.setattr(config, "MAX_JOB_INPUT_MIB", 1)
    (root / "uploads" / "a.csv").write_bytes(b"x" * (1024 * 1024 + 1))
    before = _job_count()
    response = client.post("/api/jobs", json={
        "function": "matrix2map",
        "params": {"csv_path": "uploads/a.csv", "title": "Big"},
    })
    assert response.status_code == 422
    assert response.get_json()["error"] == (
        "This job's files are 2 MiB. The maximum is 1 MiB."
    )
    assert response.get_json()["fields"]["csv_path"] == response.get_json()["error"]
    assert _job_count() == before


def test_a_results_file_counts_toward_the_job(monkeypatch):
    from app import config

    monkeypatch.setattr(config, "MAX_FILES_PER_JOB", 1)
    client, _session_id, root = _session_client()
    folder = root / "results" / ("ab" * 16)
    folder.mkdir(parents=True)
    (folder / "matrix.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (root / "uploads" / "b.csv").write_text("a,b\n3,4\n", encoding="utf-8")
    response = client.post("/api/jobs", json={
        "function": "matrix_subtract",
        "params": {
            "csv_path_a": "results/" + ("ab" * 16) + "/matrix.csv",
            "csv_path_b": "uploads/b.csv",
            "comparable_confirmed": True,
        },
    })
    assert response.status_code == 422
    assert response.get_json()["error"] == "This job uses 2 files. The maximum is 1."
    assert response.get_json()["fields"]["csv_path_a"] == response.get_json()["error"]
    assert response.get_json()["fields"]["csv_path_b"] == response.get_json()["error"]


def test_a_missing_matrix_and_an_outside_path_are_rejected():
    client, _session_id, _root = _session_client()
    missing = client.post("/api/jobs", json={
        "function": "matrix2map",
        "params": {"csv_path": "uploads/missing.csv"},
    })
    assert missing.status_code == 422
    assert missing.get_json()["error"] == "The CSV file was not found."
    outside = client.post("/api/jobs", json={
        "function": "matrix2map",
        "params": {"csv_path": "../outside.csv"},
    })
    assert outside.status_code == 422
    assert outside.get_json()["fields"]["csv_path"] == "Path is outside the session directory."


def test_a_directory_is_not_a_matrix_file():
    client, _session_id, root = _session_client()
    (root / "uploads" / "matrix.csv").mkdir()
    response = client.post("/api/jobs", json={
        "function": "matrix2map",
        "params": {"csv_path": "uploads/matrix.csv"},
    })
    assert response.status_code == 422
    assert response.get_json()["error"] == "The CSV file was not found."


def test_a_result_file_inside_the_session_is_accepted():
    client, _session_id, root = _session_client()
    folder = root / "results" / ("ab" * 16)
    folder.mkdir()
    (folder / "matrix.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    response = client.post("/api/jobs", json={
        "function": "matrix2map",
        "params": {"csv_path": "results/" + "ab" * 16 + "/matrix.csv"},
    })
    assert response.status_code == 200


def test_a_symlink_is_not_accepted_as_a_matrix():
    client, _session_id, root = _session_client()
    real = root / "uploads" / "real.csv"
    real.write_text("a,b\n1,2\n", encoding="utf-8")
    link = root / "uploads" / "link.csv"
    try:
        link.symlink_to(real)
    except OSError:
        pytest.skip("this account cannot create a symlink")
    response = client.post("/api/jobs", json={
        "function": "matrix2map",
        "params": {"csv_path": "uploads/link.csv"},
    })
    assert response.status_code == 422
    assert response.get_json()["error"] == "The CSV file was not found."


def test_a_missing_trajectory_uses_the_preprocess_message():
    client, _session_id, root = _session_client()
    (root / "uploads" / "topology.pdb").write_bytes(b"ATOM\n")
    response = client.post("/api/jobs", json={
        "function": "preprocess",
        "params": {
            "topology_path": "uploads/topology.pdb",
            "trajectory_path": "uploads/missing.pdb",
            "stride": 1,
            "molecule": "protein",
        },
    })
    assert response.status_code == 422
    assert response.get_json()["fields"]["trajectory_path"] == (
        "Could not read the trajectory or topology file."
    )


def test_automatic_ticks_for_every_span_stay_within_the_default():
    from app import config
    from app.validation import major_step, minor_step

    assert config.MAX_TICKS == 100
    assert major_step(100) == 25
    assert minor_step(25) == 5
    assert 100 // 5 + 1 == 21
    assert major_step(29) == 5
    assert minor_step(5) == 1
    assert 29 // 1 + 1 == 30
    for span in range(1, 10001):
        major = major_step(span)
        minor = minor_step(major)
        assert span // major + 1 <= config.MAX_TICKS
        assert span // minor + 1 <= config.MAX_TICKS


def test_an_explicit_map_step_over_the_cap_names_the_axis(monkeypatch):
    from app import config

    monkeypatch.setattr(config, "MAX_TICKS", 100)
    wide = validate_params(
        "matrix2map",
        {"csv_path": "uploads/a.csv", "x_minor": 1},
        dims=(2, 150),
    )
    tall = validate_params(
        "matrix2map",
        {"csv_path": "uploads/a.csv", "y_major": 1},
        dims=(150, 2),
    )
    assert wide["x_minor"] == "Too many tick marks (max 100). Use a larger step."
    assert tall["y_major"] == wide["x_minor"]
    assert "x_major" not in wide
    unknown = validate_params(
        "matrix2map",
        {"csv_path": "uploads/a.csv", "x_minor": 1},
    )
    assert "x_minor" not in unknown
    zero = validate_params(
        "matrix2map",
        {"csv_path": "uploads/a.csv", "x_major": 0},
        dims=(2, 150),
    )
    assert zero["x_major"] == "x_major must be greater than 0."
    shift = validate_params("shift", {
        "csv_path": "uploads/a.csv",
        "res1": 1,
        "res2": 1,
        "time1": 2,
        "time2": 500,
        "x_step": 1,
    })
    assert shift["x_step"] == "Too many tick marks (max 100). Use a larger step."


def test_an_explicit_shift_step_over_the_cap_is_rejected():
    params = {
        "csv_path": "uploads/a.csv",
        "res1": 1,
        "res2": 1,
        "time1": 2,
        "time2": 51,
    }
    dense = "Too many tick marks (max 100). Use a larger step."
    wide = validate_params("shift", {**params, "time2": 200, "x_step": 1})
    assert wide["x_step"] == dense
    assert validate_params("shift", {**params, "x_tick": 0.4})["x_tick"] == dense
    assert validate_params("shift", {**params, "y_max": 20, "y_step": 0.1})["y_step"] == dense
    assert validate_params("shift", {**params, "y_max": 2, "y_tick": 0.01})["y_tick"] == dense
    assert "x_step" not in validate_params("shift", params)
    assert "y_tick" not in validate_params("shift", {**params, "y_tick": 0.01})
    example = validate_params("shift", {
        **params,
        "y_min": 0,
        "y_max": 2,
        "y_step": 0.5,
        "y_tick": 0.1,
        "x_step": 5,
        "x_tick": 1,
    })
    assert example == {}
    one = validate_params("shift", {
        "csv_path": "uploads/a.csv",
        "res1": 1,
        "res2": 1,
        "time1": 2,
        "time2": 2,
        "x_tick": 0.001,
    })
    assert one["x_tick"] == dense
    overflow = validate_params("shift", {
        **params,
        "x_min": -1e308,
        "x_max": 1e308,
        "x_tick": 1e-20,
    })
    assert overflow["x_tick"] == dense
    sparse = validate_params("shift", {
        **params,
        "x_min": -1e308,
        "x_max": 1e308,
        "x_step": 1e308,
    })
    assert "x_step" not in sparse
    cancelled = validate_params("shift", {
        **params,
        "y_min": 1e18,
        "y_max": 1e18 + 128,
        "y_step": 0.1,
    })
    assert cancelled["y_step"] == dense


def test_the_worker_rejects_a_dense_explicit_map_step(monkeypatch):
    from app import config
    from app.core import dispatcher

    monkeypatch.setattr(config, "MAX_TICKS", 2)
    client, session_id, root = _session_client()
    (root / "uploads" / "a.csv").write_text("1,2\n3,4\n", encoding="utf-8")
    accepted = client.post("/api/jobs", json={
        "function": "matrix2map",
        "params": {"csv_path": "uploads/a.csv", "x_major": 1},
    })
    assert accepted.status_code == 200
    with pytest.raises(TrajMapError, match=r"^Too many tick marks \(max 2\)\. Use a larger step\.$"):
        dispatcher.run_job(
            "matrix2map",
            {"csv_path": "uploads/a.csv", "x_major": 1},
            session_id,
            "ab" * 16,
        )


def test_comparable_confirmed_is_required_for_average_and_difference():
    from app import jobs
    from app.core import dispatcher

    client, session_id, root = _session_client()
    paths = []
    for name in ("a", "b"):
        (root / "uploads" / f"{name}.csv").write_text("a,b\n1,2\n3,4\n", encoding="utf-8")
        paths.append(f"uploads/{name}.csv")
    confirm = "Confirm that the matrices are comparable."
    bodies = {
        "matrix_average": {"csv_paths": paths},
        "matrix_subtract": {"csv_path_a": paths[0], "csv_path_b": paths[1]},
    }

    def post(function, extra):
        params = dict(bodies[function])
        params.update(extra)
        return client.post("/api/jobs", json={"function": function, "params": params})

    for function in ("matrix_average", "matrix_subtract"):
        missing = post(function, {})
        assert missing.status_code == 422
        assert missing.get_json()["fields"]["comparable_confirmed"] == confirm
        denied = post(function, {"comparable_confirmed": False})
        assert denied.status_code == 422
        assert denied.get_json()["error"] == confirm
        accepted = post(function, {"comparable_confirmed": True})
        assert accepted.status_code == 200
        stored = jobs.get_job(accepted.get_json()["job_id"])["params"]
        assert stored["comparable_confirmed"] is True
        for value in ("yes", 1, 0, None):
            rejected = post(function, {"comparable_confirmed": value})
            assert rejected.status_code == 422
            assert rejected.get_json()["error"] == "comparable_confirmed must be true or false."

    finished = dispatcher.run_job(
        "matrix_average",
        {"csv_paths": paths},
        session_id,
        "ab" * 16,
    )
    assert finished["outputs"] == ["average.csv"]
    difference = dispatcher.run_job(
        "matrix_subtract",
        {"csv_path_a": paths[0], "csv_path_b": paths[1]},
        session_id,
        "cd" * 16,
    )
    assert difference["outputs"] == ["difference.csv"]


def test_map_tick_counts_follow_the_drawn_axes():
    base = {"csv_path": "uploads/a.csv"}
    # Data frames plus the reference column and the pad column: 99 + 2.
    wide = validate_params("matrix2map", {**base, "x_major": 1}, dims=(2, 99))
    assert wide["x_major"] == "Too many tick marks (max 100). Use a larger step."
    inside = validate_params("matrix2map", {**base, "x_major": 1}, dims=(2, 97))
    assert "x_major" not in inside
    # Y uses the residue count. 99 marks are within the default.
    assert "y_major" not in validate_params("matrix2map", {**base, "y_major": 1}, dims=(99, 2))
    tall = validate_params("matrix2map", {**base, "y_major": 1}, dims=(100, 2))
    assert tall["y_major"] == wide["x_major"]
    # major 250 on 10000 frames stays under the cap, and its minor step of 50 does not.
    derived = validate_params("matrix2map", {**base, "x_major": 250}, dims=(2, 10000))
    assert derived["x_major"] == wide["x_major"]
    coarse = validate_params("matrix2map", {**base, "x_major": 5000}, dims=(2, 10000))
    assert "x_major" not in coarse


def test_minor_marks_that_sit_on_major_marks_are_not_counted(monkeypatch):
    from app import config

    monkeypatch.setattr(config, "MAX_TICKS", 2)
    base = {"csv_path": "uploads/a.csv"}
    # Width 10. The label formula counts 3 minor marks; one is outside the
    # view and one sits on a major mark, so one mark is drawn.
    kept = validate_params(
        "matrix2map",
        {**base, "x_major": 6, "x_minor": 5},
        dims=(2, 8),
    )
    assert "x_major" not in kept
    assert "x_minor" not in kept
    dense = validate_params(
        "matrix2map",
        {**base, "x_major": 10, "x_minor": 1},
        dims=(2, 8),
    )
    assert dense["x_minor"] == "Too many tick marks (max 2). Use a larger step."
    monkeypatch.setattr(config, "MAX_TICKS", 16)
    quiet = validate_params(
        "matrix2map",
        {**base, "y_major": 5, "y_minor": 1},
        dims=(20, 2),
    )
    assert "y_minor" not in quiet


def test_the_worker_rejects_a_minor_step_implied_by_the_major(monkeypatch):
    from app import config
    from app.core import dispatcher

    monkeypatch.setattr(config, "MAX_TICKS", 3)
    client, session_id, root = _session_client()
    (root / "uploads" / "wide.csv").write_text("1,2,3,4\n5,6,7,8\n", encoding="utf-8")
    with pytest.raises(TrajMapError, match=r"^Too many tick marks \(max 3\)\. Use a larger step\.$"):
        dispatcher.run_job(
            "matrix2map",
            {"csv_path": "uploads/wide.csv", "x_major": 5},
            session_id,
            "ab" * 16,
        )


def test_a_non_string_color_and_an_oversized_number_are_field_errors():
    shift = {
        "csv_path": "uploads/a.csv",
        "res1": 1,
        "res2": 1,
        "time1": 2,
        "time2": 4,
    }
    color = validate_params("shift", {**shift, "color": ["red"]})
    assert color["color"].startswith("Color '")
    assert "Allowed:" in color["color"]
    assert not color["color"].endswith(".")
    huge = 10 ** 400
    cmap = validate_params("matrix2map", {"csv_path": "uploads/a.csv", "cmap": huge})
    assert cmap["cmap"] == "cmap must be a whole number."
    limits = validate_params("matrix2map", {"csv_path": "uploads/a.csv", "vmin": huge, "vmax": 1})
    assert limits["vmin"] == "vmin must be a finite number."
    client, _session_id, _root = _session_client()
    response = client.post("/api/jobs", json={
        "function": "shift",
        "params": {**shift, "color": ["red"]},
    })
    assert response.status_code == 422
    assert response.get_json()["fields"]["color"] == color["color"]


def test_a_one_sided_seismic_limit_is_mirrored_before_the_symmetry_check():
    base = {"csv_path": "uploads/a.csv", "cmap": 1}
    assert "vmin" not in validate_params("matrix2map", {**base, "vmin": -5})
    assert "vmax" not in validate_params("matrix2map", {**base, "vmax": 5})
    low = validate_params("matrix2map", {**base, "vmin": 5})
    assert low["vmin"] == "vmin and vmax must be symmetric around zero for a seismic map."
    high = validate_params("matrix2map", {**base, "vmax": -1})
    assert high["vmax"] == low["vmin"]


def test_a_non_string_path_names_the_field():
    errors = validate_params("matrix2map", {"csv_path": 12})
    assert errors == {"csv_path": "csv_path must be a file path."}


def _sidecar(root, detected):
    import json

    (root / "uploads" / "a.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (root / "uploads" / "a.csv.meta.json").write_text(
        json.dumps({"name": "a.csv", "size_bytes": 8, "detected": detected}),
        encoding="utf-8",
    )


_RANGE = (
    "This matrix has frames 2-3 and residues 1-2 (frame 1 is the empty reference)."
)


def test_dims_for_ignores_a_missing_or_unreadable_sidecar():
    from app.validation import dims_for

    _client, session_id, root = _session_client()
    assert dims_for(session_id, "uploads/missing.csv") is None
    assert dims_for(session_id, "../outside.csv") is None
    (root / "uploads" / "a.csv.meta.json").write_text("{", encoding="utf-8")
    assert dims_for(session_id, "uploads/a.csv") is None
    _sidecar(root, None)
    assert dims_for(session_id, "uploads/a.csv") is None
    _sidecar(root, {"n_residues": True, "n_frames": 2})
    assert dims_for(session_id, "uploads/a.csv") is None
    _sidecar(root, {"n_residues": 2, "n_frames": 3})
    assert dims_for(session_id, "uploads/a.csv") == (2, 3)


def test_a_shift_range_uses_the_detected_size():
    client, _session_id, root = _session_client()
    _sidecar(root, {"n_residues": 2, "n_frames": 2})
    residue = client.post("/api/jobs", json={
        "function": "shift",
        "params": {"csv_path": "uploads/a.csv", "res1": 1, "res2": 9, "time1": 2, "time2": 3},
    })
    assert residue.status_code == 422
    body = residue.get_json()
    assert body["error"] == _RANGE
    assert body["fields"]["res1"] == _RANGE
    assert body["fields"]["res2"] == _RANGE
    assert "time1" not in body["fields"]
    assert "time2" not in body["fields"]
    both = client.post("/api/jobs", json={
        "function": "shift",
        "params": {"csv_path": "uploads/a.csv", "res1": 1, "res2": 9, "time1": 2, "time2": 9},
    })
    fields = both.get_json()["fields"]
    assert fields["res1"] == _RANGE
    assert fields["res2"] == _RANGE
    assert fields["time1"] == _RANGE
    assert fields["time2"] == _RANGE


def test_an_unknown_size_does_not_reject_the_shift_range():
    client, _session_id, root = _session_client()
    (root / "uploads" / "a.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    response = client.post("/api/jobs", json={
        "function": "shift",
        "params": {"csv_path": "uploads/a.csv", "res1": 1, "res2": 9, "time1": 2, "time2": 3},
    })
    assert response.status_code == 200


def test_map_ticks_use_the_detected_size():
    client, _session_id, root = _session_client()
    _sidecar(root, {"n_residues": 2, "n_frames": 400})
    response = client.post("/api/jobs", json={
        "function": "matrix2map",
        "params": {"csv_path": "uploads/a.csv", "x_major": 1},
    })
    assert response.status_code == 422
    assert response.get_json()["error"] == "Too many tick marks (max 100). Use a larger step."
    assert response.get_json()["fields"]["x_major"] == response.get_json()["error"]


def test_a_child_shift_uses_the_parent_counts():
    from app import jobs

    client, session_id, _root = _session_client()
    parent_id = jobs.create_job(
        session_id, "preprocess", {}, expires_at="2099-01-01T00:00:00+00:00",
    )
    jobs.mark_finished(parent_id, ["matrix.csv"], {"n_residues": 2, "n_frames": 2})
    parent = jobs.get_job(parent_id)
    response = client.post("/api/jobs", json={
        "function": "shift",
        "from_token": parent["token"],
        "params": {"res1": 1, "res2": 9, "time1": 2, "time2": 3},
    })
    assert response.status_code == 422
    assert response.get_json()["fields"]["res1"] == _RANGE
    assert response.get_json()["fields"]["res2"] == _RANGE
    assert "time1" not in response.get_json()["fields"]


def _average_csv(root, name, text="a,b\n1,2\n"):
    uploads = root / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    (uploads / name).write_text(text, encoding="utf-8")
    return f"uploads/{name}"


def test_an_average_names_each_bad_matrix_and_hides_the_path():
    client, _session_id, root = _session_client()
    good = _average_csv(root, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa_good.csv")
    missing = "uploads/bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb_gone.csv"
    other = "uploads/cccccccccccccccccccccccccccccccc_also.csv"
    response = client.post("/api/jobs", json={
        "function": "matrix_average",
        "params": {
            "csv_paths": [good, missing, other],
            "comparable_confirmed": True,
        },
    })
    assert response.status_code == 422
    body = response.get_json()
    assert body["fields"]["csv_paths[1]"] == "gone.csv: The CSV file was not found."
    assert body["fields"]["csv_paths[2]"] == "also.csv: The CSV file was not found."
    assert "csv_paths[0]" not in body["fields"]
    assert "csv_paths" not in body["fields"]
    raw = str(body)
    assert "uploads/" not in raw
    assert "results/" not in raw


def test_an_average_size_error_names_the_file_that_crossed_the_limit(monkeypatch):
    from app import config

    client, _session_id, root = _session_client()
    monkeypatch.setattr(config, "MAX_JOB_INPUT_MIB", 1)
    first = _average_csv(root, "dddddddddddddddddddddddddddddddd_small.csv", "a,b\n1,2\n")
    uploads = root / "uploads"
    (uploads / "eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee_big.csv").write_bytes(b"x" * (1024 * 1024 + 1))
    response = client.post("/api/jobs", json={
        "function": "matrix_average",
        "params": {
            "csv_paths": [first, "uploads/eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee_big.csv"],
            "comparable_confirmed": True,
        },
    })
    assert response.status_code == 422
    body = response.get_json()
    assert body["fields"]["csv_paths"] == (
        "This job's files are 2 MiB. The maximum is 1 MiB. "
        "big.csv pushed the job over the limit."
    )
    assert "uploads/" not in str(body)


def test_one_average_matrix_still_uses_the_list_field():
    errors = validate_params("matrix_average", {
        "csv_paths": ["uploads/a.csv"],
        "comparable_confirmed": True,
    })
    assert errors["csv_paths"] == "At least 2 matrices are required for an average."
    assert "csv_paths[0]" not in errors


def test_the_analyze_page_has_a_slot_for_each_starting_average_matrix():
    from app import create_app

    text = create_app().test_client().get("/analyze").get_data(as_text=True)
    assert 'data-error-for="csv_paths[0]"' in text
    assert 'data-error-for="csv_paths[1]"' in text
    assert 'data-error-for="csv_paths"' in text
