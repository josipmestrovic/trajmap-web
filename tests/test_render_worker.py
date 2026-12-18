"""Render drawing and the render worker. The worker loop arrives in later commits."""

import uuid

import pytest

_TINY = "0,1,2,3\n0.1,0.2,0.3,0.4\n0.2,0.1,0.4,0.3\n"


def _init():
    from app import db

    db.init_db()


def _write_csv(session_id: str, name: str, text: str = _TINY) -> str:
    from app import config

    folder = config.SESSIONS_DIR / session_id / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text, encoding="utf-8")
    return f"uploads/{name}"


def _finish(session_id: str, function: str, params: dict, outputs: list[str]):
    from app import jobs

    job_id = jobs.create_job(session_id, function, params)
    jobs.claim_next_job()
    jobs.mark_finished(job_id, outputs, {})
    return jobs.get_job(job_id)


def test_a_map_render_writes_the_revision_and_keeps_the_original():
    from app import config
    from app.core.dispatcher import draw_map_revision

    _init()
    session_id = "session-one"
    relative = _write_csv(session_id, "map.csv")
    job = _finish(session_id, "matrix2map", {"csv_path": relative, "title": "First"}, ["map.png"])
    original = config.SESSIONS_DIR / session_id / "results" / job["id"] / "map.png"
    original.parent.mkdir(parents=True, exist_ok=True)
    original.write_bytes(b"original")
    draw_map_revision(job, 1, {"title": "Redraw"})
    revision = (
        config.SESSIONS_DIR / session_id / "results" / job["id"] / "render" / "1" / "map.png"
    )
    assert revision.is_file()
    assert original.read_bytes() == b"original"


def test_a_shift_render_writes_shift_csv_and_graph():
    from app import config
    from app.core.dispatcher import draw_shift_revision

    _init()
    session_id = "session-one"
    relative = _write_csv(session_id, "shift.csv")
    params = {
        "csv_path": relative,
        "res1": 1,
        "res2": 2,
        "time1": 2,
        "time2": 4,
    }
    job = _finish(session_id, "shift", params, ["shift.csv", "graph.png"])
    draw_shift_revision(job, 1, {"title": "Shift"})
    folder = config.SESSIONS_DIR / session_id / "results" / job["id"] / "render" / "1"
    assert (folder / "shift.csv").is_file()
    assert (folder / "graph.png").is_file()


def test_a_render_uses_the_parent_matrix_and_ignores_paths_in_params():
    from app import config, jobs
    from app.core.dispatcher import draw_map_revision

    _init()
    session_id = uuid.uuid4().hex
    parent = _finish(
        session_id,
        "preprocess",
        {"topology_path": "uploads/t.pdb", "trajectory_path": "uploads/t.pdb"},
        ["matrix.csv"],
    )
    matrix = config.SESSIONS_DIR / session_id / "results" / parent["id"] / "matrix.csv"
    matrix.parent.mkdir(parents=True, exist_ok=True)
    matrix.write_text(_TINY, encoding="utf-8")
    child_id = jobs.create_job(session_id, "matrix2map", {"csv_from_job": parent["id"]})
    jobs.claim_next_job()
    jobs.mark_finished(child_id, ["map.png"], {})
    child = jobs.get_job(child_id)
    draw_map_revision(child, 1, {"csv_path": "uploads/missing.csv", "title": "From parent"})
    picture = (
        config.SESSIONS_DIR / session_id / "results" / child_id / "render" / "1" / "map.png"
    )
    assert picture.is_file()


def test_invalid_params_fail_with_the_validator_message():
    from app.core.dispatcher import draw_map_revision, draw_shift_revision
    from app.core.errors import TrajMapError

    _init()
    session_id = "session-one"
    relative = _write_csv(session_id, "map.csv")
    job = _finish(session_id, "matrix2map", {"csv_path": relative}, ["map.png"])
    with pytest.raises(TrajMapError, match="cmap must be a whole number from 0 to 4."):
        draw_map_revision(job, 1, {"cmap": 99})
    shift = _finish(
        session_id,
        "shift",
        {"csv_path": relative, "res1": 1, "res2": 1, "time1": 2, "time2": 2},
        ["shift.csv"],
    )
    with pytest.raises(TrajMapError, match="residues 1-"):
        draw_shift_revision(shift, 1, {"res2": 50})


def test_an_unsupported_function_is_rejected():
    from app.core.dispatcher import draw_map_revision
    from app.core.errors import TrajMapError

    _init()
    job = _finish(
        "session-one",
        "preprocess",
        {"topology_path": "uploads/t.pdb", "trajectory_path": "uploads/t.pdb"},
        ["matrix.csv"],
    )
    with pytest.raises(TrajMapError, match="^This job does not support rendering.$"):
        draw_map_revision(job, 1, {})


def test_an_unfinished_job_is_rejected():
    from app import jobs
    from app.core.dispatcher import draw_map_revision
    from app.core.errors import TrajMapError

    _init()
    job_id = jobs.create_job("session-one", "matrix2map", {"csv_path": "uploads/a.csv"})
    job = jobs.get_job(job_id)
    with pytest.raises(TrajMapError, match="^Only a finished job can be rendered.$"):
        draw_map_revision(job, 1, {})
