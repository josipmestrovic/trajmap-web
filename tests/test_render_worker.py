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


def _targets():
    import sys
    from pathlib import Path

    tests_dir = str(Path(__file__).resolve().parent)
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)
    import worker_targets

    return worker_targets


def _revision(session_id: str, job_id: str, revision: int):
    from app import config

    return config.SESSIONS_DIR / session_id / "results" / job_id / "render" / str(revision)


def test_revision_two_replaces_revision_one():
    import json

    from app import config, jobs
    from app.render_worker import run_once
    from app.renders import request_render

    _init()
    session_id = "session-one"
    relative = _write_csv(session_id, "map.csv")
    job = _finish(session_id, "matrix2map", {"csv_path": relative, "title": "First"}, ["map.png"])
    original = config.SESSIONS_DIR / session_id / "results" / job["id"] / "map.png"
    original.parent.mkdir(parents=True, exist_ok=True)
    original.write_bytes(b"original")
    request_render(job["id"], {"title": "One"})
    assert run_once() is True
    stored = json.loads(jobs.get_job(job["id"])["render_json"])
    assert stored["revision"] == 1
    assert stored["params"] == {"title": "One"}
    assert (_revision(session_id, job["id"], 1) / "map.png").is_file()
    assert original.read_bytes() == b"original"
    request_render(job["id"], {"title": "Two"})
    assert run_once() is True
    stored = json.loads(jobs.get_job(job["id"])["render_json"])
    assert stored["revision"] == 2
    assert stored["params"] == {"title": "Two"}
    assert not _revision(session_id, job["id"], 1).exists()
    assert (_revision(session_id, job["id"], 2) / "map.png").is_file()
    assert original.read_bytes() == b"original"


def test_a_superseded_running_render_deletes_its_folder():
    from app import jobs
    from app.render_worker import run_once
    from app.renders import request_render

    _init()
    session_id = "session-one"
    relative = _write_csv(session_id, "map.csv")
    job = _finish(session_id, "matrix2map", {"csv_path": relative}, ["map.png"])
    request_render(job["id"], {"title": "Old"})
    assert run_once(runner=_targets().finish_render_after_a_newer_request) is True
    assert jobs.get_job(job["id"])["render_json"] is None
    assert not _revision(session_id, job["id"], 1).exists()
    assert _statuses_of(job["id"]) == [(1, "superseded"), (2, "queued")]


def _statuses_of(job_id: str):
    import sqlite3

    from app import config

    conn = sqlite3.connect(config.DB_PATH)
    try:
        return list(
            conn.execute(
                "SELECT revision, status FROM renders WHERE job_id = ? ORDER BY revision",
                (job_id,),
            )
        )
    finally:
        conn.close()


def test_a_deleted_job_cleans_the_revision_folder():
    from app import config, jobs
    from app.render_worker import run_once
    from app.renders import request_render

    _init()
    session_id = "session-one"
    relative = _write_csv(session_id, "map.csv")
    job = _finish(session_id, "matrix2map", {"csv_path": relative}, ["map.png"])
    request_render(job["id"], {"title": "Gone"})
    assert run_once(runner=_targets().delete_job_during_render) is True
    assert jobs.get_job(job["id"]) is None
    assert not (config.SESSIONS_DIR / session_id / "results" / job["id"]).exists()


def test_a_render_timeout_fails_the_render():
    from app.render_worker import run_once
    from app.renders import request_render

    _init()
    session_id = "session-one"
    relative = _write_csv(session_id, "map.csv")
    job = _finish(session_id, "matrix2map", {"csv_path": relative}, ["map.png"])
    request_render(job["id"], {"title": "Slow"})
    assert run_once(runner=_targets().sleep_render, timeout_seconds=1) is True
    assert _statuses_of(job["id"]) == [(1, "failed")]
    message = _error_of(job["id"])
    assert message == "The render took longer than 1 minute and was stopped."
    assert not _revision(session_id, job["id"], 1).exists()


def _error_of(job_id: str) -> str | None:
    import sqlite3

    from app import config

    conn = sqlite3.connect(config.DB_PATH)
    try:
        row = conn.execute(
            "SELECT error_message FROM renders WHERE job_id = ? ORDER BY revision",
            (job_id,),
        ).fetchone()
    finally:
        conn.close()
    return None if row is None else row[0]


def test_a_resource_limit_stops_the_render():
    from app.limits_watch import LimitEvent
    from app.render_worker import run_once
    from app.renders import request_render

    _init()
    session_id = "session-one"
    relative = _write_csv(session_id, "map.csv")
    job = _finish(session_id, "matrix2map", {"csv_path": relative}, ["map.png"])
    request_render(job["id"], {"title": "Big"})
    assert run_once(
        runner=_targets().sleep_render,
        timeout_seconds=30,
        watchers=(lambda: LimitEvent("workspace", 4),),
    ) is True
    assert _error_of(job["id"]) == (
        "The render exceeded its storage limit of 4 MiB and was stopped."
    )


def test_a_child_crash_uses_the_crash_message():
    from app.render_worker import CRASH_MESSAGE, run_once
    from app.renders import request_render

    _init()
    session_id = "session-one"
    relative = _write_csv(session_id, "map.csv")
    job = _finish(session_id, "matrix2map", {"csv_path": relative}, ["map.png"])
    request_render(job["id"], {"title": "Crash"})
    assert run_once(runner=_targets().crash_render, timeout_seconds=30) is True
    assert _error_of(job["id"]) == CRASH_MESSAGE


def test_an_unexpected_exception_logs_the_traceback(caplog):
    import logging

    from app.job_runner import UNEXPECTED_MESSAGE
    from app.render_worker import run_once
    from app.renders import request_render

    _init()
    session_id = "session-one"
    relative = _write_csv(session_id, "map.csv")
    job = _finish(session_id, "matrix2map", {"csv_path": relative}, ["map.png"])
    request_render(job["id"], {"title": "Boom"})
    caplog.set_level(logging.ERROR, logger="trajmap.render_worker")
    assert run_once(runner=_targets().boom_render, timeout_seconds=30) is True
    assert _error_of(job["id"]) == UNEXPECTED_MESSAGE
    assert "render boom" in caplog.text
