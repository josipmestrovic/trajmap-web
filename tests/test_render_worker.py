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


def test_a_null_render_param_clears_the_job_value():
    from app.core.dispatcher import _merged_render_params

    merged = _merged_render_params(
        {"x_major": 5, "title": "Old", "csv_path": "uploads/a.csv"},
        {"x_major": None, "title": "New", "csv_path": "uploads/other.csv"},
    )
    assert "x_major" not in merged
    assert merged["title"] == "New"
    assert merged["csv_path"] == "uploads/a.csv"
    kept = _merged_render_params({"x_major": 5}, {"title": "New"})
    assert kept["x_major"] == 5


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
    draw_shift_revision(job, 1, {"title": "Shift", "label": "A"})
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
    stored = _finish(
        session_id,
        "shift",
        {
            "csv_path": relative,
            "res1": 1,
            "res2": 1,
            "time1": 2,
            "time2": 2,
            "dpi": 0,
        },
        ["shift.csv"],
    )
    with pytest.raises(TrajMapError, match=r"^dpi must be greater than 0\.$"):
        draw_shift_revision(stored, 1, {"title": "Redraw"})
    dense = _finish(
        session_id,
        "shift",
        {
            "csv_path": relative,
            "res1": 1,
            "res2": 1,
            "time1": 2,
            "time2": 4,
            "y_tick": 0.001,
        },
        ["shift.csv"],
    )
    with pytest.raises(
        TrajMapError, match=r"^Too many tick marks \(max 100\)\. Use a larger step\.$",
    ):
        draw_shift_revision(dense, 1, {"title": "Redraw"})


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


def test_sigterm_keeps_a_finished_render_and_leaves_the_queue(monkeypatch):
    import json

    from app import jobs, worker
    from app.render_worker import run_once
    from app.renders import request_render

    _init()
    worker.reset_stop()
    session_id = "session-one"
    relative = _write_csv(session_id, "map.csv")
    first = _finish(session_id, "matrix2map", {"csv_path": relative}, ["map.png"])
    second_id = jobs.create_job(session_id, "matrix2map", {"csv_path": relative})
    jobs.claim_next_job()
    jobs.mark_finished(second_id, ["map.png"], {})
    request_render(first["id"], {"title": "Keep"})
    request_render(second_id, {"title": "Later"})

    def wait(proc, timeout_seconds, watchers=()):
        proc.join(15)
        worker.request_stop()
        return "stopped"

    monkeypatch.setattr(worker, "_wait_for_child", wait)
    assert run_once(runner=_targets().finish_render, timeout_seconds=30) is True
    stored = json.loads(jobs.get_job(first["id"])["render_json"])
    assert stored["revision"] == 1
    assert _statuses_of(second_id) == [(1, "queued")]
    worker.reset_stop()


def test_startup_recovery_deletes_partial_folders():
    import sqlite3

    from app import config
    from app.render_worker import clear_leftover_render_results, recover_partial_folders
    from app.renders import claim_next_render, request_render

    _init()
    session_id = "session-one"
    relative = _write_csv(session_id, "map.csv")
    job = _finish(session_id, "matrix2map", {"csv_path": relative}, ["map.png"])
    request_render(job["id"], {"title": "Partial"})
    running = claim_next_render()
    folder = _revision(session_id, job["id"], 1)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "map.png").write_bytes(b"partial")
    conn = sqlite3.connect(config.DB_PATH)
    try:
        conn.execute(
            "INSERT INTO renders (job_id, revision, params_json, status, created_at) "
            "VALUES (NULL, 1, '{}', 'running', '2026-01-01T00:00:00+00:00')"
        )
        conn.commit()
    finally:
        conn.close()
    leftover = config.DATA_DIR / "render-results" / "old.json"
    leftover.parent.mkdir(parents=True, exist_ok=True)
    leftover.write_text("{}", encoding="utf-8")
    clear_leftover_render_results()
    recover_partial_folders()
    assert not folder.exists()
    assert not leftover.exists()
    assert _statuses_of(job["id"]) == [(1, "failed")]
    conn = sqlite3.connect(config.DB_PATH)
    try:
        orphan = conn.execute(
            "SELECT status FROM renders WHERE job_id IS NULL"
        ).fetchone()
    finally:
        conn.close()
    assert orphan[0] == "failed"


def test_startup_recovery_survives_a_locked_folder(monkeypatch):
    from app.render_worker import recover_partial_folders
    from app.renders import claim_next_render, request_render
    import app.render_worker as render_worker

    _init()
    session_id = "session-one"
    relative = _write_csv(session_id, "map.csv")
    job = _finish(session_id, "matrix2map", {"csv_path": relative}, ["map.png"])
    request_render(job["id"], {"title": "Locked"})
    claim_next_render()
    folder = _revision(session_id, job["id"], 1)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "map.png").write_bytes(b"partial")

    def locked(*_args, **_kwargs):
        raise OSError("locked")

    monkeypatch.setattr(render_worker.shutil, "rmtree", locked)
    recover_partial_folders()
    assert _statuses_of(job["id"]) == [(1, "failed")]


def test_a_second_render_worker_exits_while_the_job_worker_holds_its_own_lock():
    from app import config, worker
    from app.render_worker import run_forever

    _init()
    job_lock = worker.acquire_worker_lock()
    render_lock = worker.acquire_worker_lock(config.DATA_DIR / "render-worker.lock")
    try:
        assert job_lock is not None
        assert render_lock is not None
        run_forever()
        assert job_lock.closed is False
    finally:
        worker.release_worker_lock(render_lock)
        worker.release_worker_lock(job_lock)


def test_an_error_outside_the_child_fails_the_render_and_backs_off(monkeypatch):
    from app.render_worker import run_once
    from app.renders import request_render
    import app.render_worker as render_worker

    _init()
    render_worker._error_streak = 0
    session_id = "session-one"
    relative = _write_csv(session_id, "map.csv")
    job = _finish(session_id, "matrix2map", {"csv_path": relative}, ["map.png"])
    request_render(job["id"], {"title": "Outside"})
    waits = []

    def explode(*_args, **_kwargs):
        raise RuntimeError("outside")

    monkeypatch.setattr(render_worker, "execute_render", explode)
    monkeypatch.setattr(render_worker, "_sleep_until_stop", lambda seconds: waits.append(seconds))
    assert run_once() is True
    assert _error_of(job["id"]) == "Unexpected server error. Please try again later."
    assert waits == [0.5]


def test_ctrl_c_stops_the_render_child(monkeypatch):
    import os
    import signal

    from app import worker
    from app.render_worker import STOP_MESSAGE, run_once
    from app.renders import request_render

    _init()
    worker.reset_stop()
    session_id = "session-one"
    relative = _write_csv(session_id, "map.csv")
    job = _finish(session_id, "matrix2map", {"csv_path": relative}, ["map.png"])
    request_render(job["id"], {"title": "Interrupt"})
    stopped = []

    def wait(proc, timeout_seconds, watchers=()):
        raise KeyboardInterrupt

    monkeypatch.setattr(worker, "_wait_for_child", wait)
    monkeypatch.setattr(worker, "_stop_child", lambda proc: stopped.append(proc.pid))
    with pytest.raises(KeyboardInterrupt):
        run_once(runner=_targets().sleep_render, timeout_seconds=30)
    assert stopped
    assert _error_of(job["id"]) == STOP_MESSAGE
    for pid in stopped:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    worker.reset_stop()


def test_cleanup_keeps_a_job_while_its_render_is_running():
    from app import jobs
    from app.renders import claim_next_render, mark_render_failed, request_render
    from app.retention import _drop_row, delete_session_jobs

    _init()
    session_id = "session-one"
    relative = _write_csv(session_id, "map.csv")
    job = _finish(session_id, "matrix2map", {"csv_path": relative}, ["map.png"])
    request_render(job["id"], {"title": "Busy"})
    running = claim_next_render()
    assert _drop_row(jobs.get_job(job["id"])) is False
    delete_session_jobs(session_id)
    assert jobs.get_job(job["id"]) is not None
    mark_render_failed(running["id"], "done")
    delete_session_jobs(session_id)
    assert jobs.get_job(job["id"]) is None


_PREVIEW = "ab" * 16


def _build_examples():
    import importlib.util
    from pathlib import Path

    from app import config

    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location(
        "build_samples", root / "scripts" / "build_samples.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.build_examples(Path(config.DATA_DIR))


def _file_hashes(root):
    import hashlib
    from pathlib import Path

    root = Path(root)
    found = {}
    if not root.is_dir():
        return found
    for path in root.rglob("*"):
        if path.is_file():
            found[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def test_example_previews_draw_without_touching_published_files():
    from pathlib import Path

    from app import config
    from app.render_worker import run_once
    from app.renders import last_good_preview, request_preview

    _init()
    _build_examples()
    catalog = _file_hashes(Path(__file__).resolve().parents[1] / "app" / "sample_data")
    examples = _file_hashes(Path(config.DATA_DIR) / "samples" / "examples")
    request_preview("map", _PREVIEW, {"title": "Preview map"})
    request_preview("shift", _PREVIEW, {"title": "Preview shift"})
    request_preview("average", _PREVIEW, {"title": "Preview average"})
    assert run_once() is True
    assert run_once() is True
    assert run_once() is True
    preview_root = config.DATA_DIR / "sample-previews" / _PREVIEW
    assert (preview_root / "map" / "1" / "map.png").is_file()
    assert (preview_root / "shift" / "1" / "graph.png").is_file()
    assert (preview_root / "shift" / "1" / "shift.csv").is_file()
    assert (preview_root / "average" / "1" / "map.png").is_file()
    assert last_good_preview("map", _PREVIEW)["revision"] == 1
    assert _file_hashes(Path(__file__).resolve().parents[1] / "app" / "sample_data") == catalog
    assert _file_hashes(Path(config.DATA_DIR) / "samples" / "examples") == examples


def test_a_newer_preview_revision_removes_the_previous_folder():
    from app import config
    from app.render_worker import run_once
    from app.renders import request_preview

    _init()
    _build_examples()
    request_preview("map", _PREVIEW, {"title": "One"})
    assert run_once() is True
    request_preview("map", _PREVIEW, {"title": "Two"})
    assert run_once() is True
    root = config.DATA_DIR / "sample-previews" / _PREVIEW / "map"
    assert not (root / "1").exists()
    assert (root / "2" / "map.png").is_file()


def test_a_failed_preview_removes_its_revision_folder():
    from app import config
    from app.render_worker import run_once
    from app.renders import request_preview

    _init()
    _build_examples()
    request_preview("map", _PREVIEW, {"cmap": 99})
    assert run_once() is True
    folder = config.DATA_DIR / "sample-previews" / _PREVIEW / "map" / "1"
    assert not folder.exists()


def test_startup_recovery_removes_a_partial_preview_folder():
    from app import config
    from app.render_worker import recover_partial_folders
    from app.renders import claim_next_render, latest_preview, request_preview

    _init()
    request_preview("map", _PREVIEW, {"title": "Partial"})
    claimed = claim_next_render()
    folder = config.DATA_DIR / "sample-previews" / _PREVIEW / "map" / "1"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "map.png").write_bytes(b"partial")
    recover_partial_folders()
    assert not folder.exists()
    assert latest_preview("map", _PREVIEW)["status"] == "failed"
    assert claimed["preview_id"] == _PREVIEW
