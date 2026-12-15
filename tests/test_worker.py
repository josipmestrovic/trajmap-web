"""Worker lifecycle: interrupted jobs, the child process, timeout, and cleanup.

run_forever is not called here. It loops, takes the lock, and handles signals.
"""

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path


def _worker_targets():
    """Load tests/worker_targets.py without importing the mdtraj `tests` package.

    That package is installed in site-packages. Putting this directory on
    sys.path lets the spawned child import worker_targets by name.
    """
    tests_dir = str(Path(__file__).resolve().parent)
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)
    import worker_targets

    return worker_targets


def _point_data_at(monkeypatch, tmp_path):
    from app import config

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SESSIONS_DIR", data / "sessions")
    monkeypatch.setattr(config, "DB_PATH", data / "trajmap.db")
    return data


def test_jobs_left_running_are_interrupted_when_the_worker_starts(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app import db, jobs
    from app.worker import recover_interrupted_jobs

    db.init_db()

    session_id = "session-one"
    running = jobs.create_job(session_id, "validate_csv", {"csv_path": "uploads/a.csv"})
    jobs.claim_next_job()
    queued = jobs.create_job(session_id, "validate_csv", {"csv_path": "uploads/b.csv"})
    partial = data / "sessions" / session_id / "results" / running
    partial.mkdir(parents=True)
    (partial / "partial.txt").write_text("half", encoding="utf-8")

    recover_interrupted_jobs()

    failed = jobs.get_job(running)
    assert failed["status"] == "interrupted"
    assert failed["error_code"] is None
    assert failed["error_message"] == (
        "The server restarted while this job was running. Please run it again."
    )
    assert jobs.get_job(queued)["status"] == "queued"
    assert not partial.exists()
    assert Path(data / "trajmap.db").is_file()


def test_a_locked_results_folder_does_not_stop_startup(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app import db, jobs
    from app import worker
    from app.worker import recover_interrupted_jobs

    db.init_db()
    session_id = "session-one"
    first = jobs.create_job(session_id, "validate_csv", {"csv_path": "uploads/a.csv"})
    jobs.claim_next_job()
    second = jobs.create_job(session_id, "validate_csv", {"csv_path": "uploads/b.csv"})
    connection = db.get_connection()
    try:
        connection.execute(
            "UPDATE jobs SET status = 'running' WHERE id = ?",
            (second,),
        )
        connection.commit()
    finally:
        connection.close()
    for job_id in (first, second):
        folder = data / "sessions" / session_id / "results" / job_id
        folder.mkdir(parents=True)
        (folder / "partial.txt").write_text("half", encoding="utf-8")
    leftover = data / "job-results" / "old.json"
    leftover.parent.mkdir(parents=True)
    leftover.write_text("{}", encoding="utf-8")
    real_rmtree = worker.shutil.rmtree
    real_unlink = worker.Path.unlink

    def refuse_first(path, *args, **kwargs):
        if first in str(path):
            raise PermissionError("locked")
        return real_rmtree(path, *args, **kwargs)

    def refuse_leftover(self, missing_ok=False):
        if self.name == "old.json":
            raise PermissionError("locked")
        return real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(worker.shutil, "rmtree", refuse_first)
    monkeypatch.setattr(worker.Path, "unlink", refuse_leftover)
    recover_interrupted_jobs()
    first_job = jobs.get_job(first)
    second_job = jobs.get_job(second)
    assert first_job["status"] == "interrupted"
    assert first_job["error_code"] is None
    assert second_job["status"] == "interrupted"
    assert second_job["error_code"] is None
    assert leftover.is_file()


def test_startup_removes_leftover_job_result_files(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app import db
    from app.worker import recover_interrupted_jobs

    db.init_db()
    folder = data / "job-results"
    folder.mkdir()
    leftover = folder / "old.json"
    leftover.write_text("{}", encoding="utf-8")

    recover_interrupted_jobs()

    assert not leftover.exists()
    assert (data / "trajmap.db").is_file()


def test_a_job_finishes_through_the_child(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app import db, jobs
    from app.worker import execute_job

    db.init_db()
    session_id = "session-one"
    uploads = data / "sessions" / session_id / "uploads"
    uploads.mkdir(parents=True)
    (uploads / "matrix.csv").write_text("a,b\n1,2\n3,4\n", encoding="utf-8")
    job_id = jobs.create_job(session_id, "validate_csv", {"csv_path": "uploads/matrix.csv"})
    job = jobs.claim_next_job()

    execute_job(job)

    finished = jobs.get_job(job_id)
    assert finished["status"] == "finished"
    assert finished["outputs"]["metadata"]["n_residues"] == 2
    assert finished["outputs"]["metadata"]["n_frames"] == 2
    assert not (data / "job-results" / f"{job_id}.json").exists()


def test_preprocess_keeps_the_longer_timeout(monkeypatch, tmp_path):
    _point_data_at(monkeypatch, tmp_path)
    from app import config
    from app.worker import timeout_for

    assert timeout_for("preprocess") == config.PREPROCESS_TIMEOUT_SECONDS
    assert timeout_for("matrix2map") == config.JOB_TIMEOUT_SECONDS
    assert config.PREPROCESS_TIMEOUT_SECONDS > config.JOB_TIMEOUT_SECONDS


def test_a_slow_job_is_stopped_and_the_next_job_runs(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    import threading
    import time

    from app import config, db, jobs
    from app.worker import execute_job

    worker_targets = _worker_targets()

    monkeypatch.setattr(config, "JOB_KILL_GRACE_SECONDS", 1)
    db.init_db()
    session_id = "session-one"
    slow = jobs.create_job(session_id, "matrix2map", {"csv_path": "uploads/a.csv"})
    jobs.claim_next_job()
    nxt = jobs.create_job(session_id, "validate_csv", {"csv_path": "uploads/b.csv"})
    slow_job = jobs.get_job(slow)
    partial = data / "sessions" / session_id / "results" / slow
    marker = partial / "partial.txt"
    # Long enough that spawn can write the file before the kill. 15 seconds
    # still rounds up to one minute in the message.
    seen = {"partial": False}

    def watch():
        for _ in range(200):
            if marker.is_file():
                seen["partial"] = True
                return
            time.sleep(0.05)

    threading.Thread(target=watch, daemon=True).start()
    execute_job(slow_job, runner=worker_targets.sleep_past_timeout, timeout_seconds=15)

    failed = jobs.get_job(slow)
    assert failed["status"] == "timeout"
    assert failed["error_code"] is None
    assert failed["error_message"] == "The job took longer than 1 minute and was stopped."
    assert seen["partial"]
    assert not partial.exists()
    assert not (data / "job-results" / f"{slow}.json").exists()

    claimed = jobs.claim_next_job()
    assert claimed["id"] == nxt
    execute_job(claimed, runner=worker_targets.finish_ok, timeout_seconds=30)
    assert jobs.get_job(nxt)["status"] == "finished"


def _claimed_job(session_id: str, function: str = "validate_csv"):
    from app import jobs

    job_id = jobs.create_job(session_id, function, {"csv_path": "uploads/a.csv"})
    jobs.claim_next_job()
    return job_id, jobs.get_job(job_id)


def _failed_log(data, session_id: str) -> dict:
    import json

    log = json.loads((data / "sessions" / session_id / "session.json").read_text(encoding="utf-8"))
    return log["jobs"][-1]


def test_a_child_that_exits_hard_uses_the_crash_message(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app import db, jobs
    from app.job_runner import CRASH_MESSAGE
    from app.worker import execute_job

    db.init_db()
    session_id = "session-one"
    job_id, job = _claimed_job(session_id)
    partial = data / "sessions" / session_id / "results" / job_id
    execute_job(job, runner=_worker_targets().exit_hard, timeout_seconds=30)
    failed = jobs.get_job(job_id)
    assert failed["status"] == "failed"
    assert failed["error_code"] == "crash"
    assert failed["error_message"] == CRASH_MESSAGE
    assert not partial.exists()
    assert _failed_log(data, session_id)["status"] == "failed"


def test_a_log_error_still_deletes_the_partial_folder(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app import db, jobs, sessions
    from app.worker import _finish_failed

    db.init_db()
    job_id, job = _claimed_job("session-one")
    folder = data / "sessions" / job["session_id"] / "results" / job_id
    folder.mkdir(parents=True)
    (folder / "partial.txt").write_text("half", encoding="utf-8")

    def broken_log(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(sessions, "append_log", broken_log)
    message = "The file has no protein atoms. Check the molecule type."
    _finish_failed(job, message)
    assert jobs.get_job(job_id)["error_message"] == message
    assert not folder.exists()


def test_a_status_write_error_still_deletes_the_partial_folder(monkeypatch, tmp_path):
    import pytest

    data = _point_data_at(monkeypatch, tmp_path)
    from app import db, jobs
    from app.worker import _finish_failed

    db.init_db()
    job_id, job = _claimed_job("session-one")
    folder = data / "sessions" / job["session_id"] / "results" / job_id
    folder.mkdir(parents=True)
    (folder / "partial.txt").write_text("half", encoding="utf-8")

    def broken_status(*_args, **_kwargs):
        raise OSError("database locked")

    monkeypatch.setattr(jobs, "mark_ended", broken_status)
    with pytest.raises(OSError, match="database locked"):
        _finish_failed(job, "The job took longer than 1 minute and was stopped.")
    assert not folder.exists()


def test_a_locked_folder_on_timeout_keeps_the_timeout_message(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app import db, jobs, worker
    from app.worker import _fail_and_clean

    db.init_db()
    job_id, job = _claimed_job("session-one")
    folder = data / "sessions" / job["session_id"] / "results" / job_id
    folder.mkdir(parents=True)
    result_file = data / "job-results" / f"{job_id}.json"
    result_file.parent.mkdir(parents=True)

    def locked(*_args, **_kwargs):
        raise PermissionError("locked")

    monkeypatch.setattr(worker.shutil, "rmtree", locked)
    message = "The job took longer than 1 minute and was stopped."
    _fail_and_clean(job, message, result_file)
    assert jobs.get_job(job_id)["error_message"] == message


def test_fail_and_clean_records_a_timeout(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app import db, jobs
    from app.worker import _fail_and_clean

    db.init_db()
    session_id = "session-one"
    job_id, job = _claimed_job(session_id)
    result_file = data / "job-results" / f"{job_id}.json"
    message = "The job took longer than 1 minute and was stopped."
    _fail_and_clean(job, message, result_file, status=jobs.STATUS_TIMEOUT)
    stored = jobs.get_job(job_id)
    assert stored["status"] == "timeout"
    assert stored["error_code"] is None
    assert stored["error_message"] == message
    assert _failed_log(data, session_id)["status"] == "timeout"


def test_a_locked_partial_folder_does_not_replace_the_message(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app import db, jobs, worker
    from app.worker import _finish_failed

    db.init_db()
    job_id, job = _claimed_job("session-one")
    folder = data / "sessions" / job["session_id"] / "results" / job_id
    folder.mkdir(parents=True)
    (folder / "partial.txt").write_text("half", encoding="utf-8")

    def locked(*_args, **_kwargs):
        raise PermissionError("locked")

    monkeypatch.setattr(worker.shutil, "rmtree", locked)
    message = "The file has no protein atoms. Check the molecule type."
    _finish_failed(job, message)
    assert jobs.get_job(job_id)["error_message"] == message
    assert folder.is_dir()


def test_a_trajmap_error_removes_partial_files_and_keeps_its_message(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app import db, jobs
    from app.worker import execute_job

    db.init_db()
    session_id = "session-one"
    job_id, job = _claimed_job(session_id)
    partial = data / "sessions" / session_id / "results" / job_id
    execute_job(job, runner=_worker_targets().raise_trajmap, timeout_seconds=30)
    failed = jobs.get_job(job_id)
    assert failed["status"] == "failed"
    assert failed["error_message"] == "The file has no protein atoms. Check the molecule type."
    assert not partial.exists()
    assert _failed_log(data, session_id)["status"] == "failed"
    assert _failed_log(data, session_id)["error"] == failed["error_message"]


def test_an_unexpected_exception_keeps_the_generic_message(monkeypatch, tmp_path, caplog):
    data = _point_data_at(monkeypatch, tmp_path)
    import logging

    from app import db, jobs
    from app.job_runner import UNEXPECTED_MESSAGE
    from app.worker import execute_job

    db.init_db()
    session_id = "session-one"
    job_id, job = _claimed_job(session_id)
    partial = data / "sessions" / session_id / "results" / job_id
    with caplog.at_level(logging.ERROR, logger="trajmap.worker"):
        execute_job(job, runner=_worker_targets().raise_error, timeout_seconds=30)
    failed = jobs.get_job(job_id)
    assert failed["status"] == "failed"
    assert failed["error_message"] == UNEXPECTED_MESSAGE
    assert "boom from the child" in caplog.text
    assert not partial.exists()
    assert _failed_log(data, session_id)["status"] == "failed"


def test_results_page_started_at_matches_the_api_clock(monkeypatch, tmp_path):
    _point_data_at(monkeypatch, tmp_path)
    import re

    from app import create_app, db, jobs

    db.init_db()
    client = create_app().test_client()
    client.get("/")
    with client.session_transaction() as sess:
        session_id = sess["sid"]
    job_id = jobs.create_job(session_id, "validate_csv", {"csv_path": "uploads/a.csv"})
    jobs.claim_next_job()
    page = client.get(f"/results/{job_id}").get_data(as_text=True)
    match = re.search(r'data-started="([^"]*)"', page)
    assert match is not None
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", match.group(1))


def _results_page_for_status(monkeypatch, tmp_path, status, error_message):
    _point_data_at(monkeypatch, tmp_path)
    from app import create_app, db, jobs

    db.init_db()
    client = create_app().test_client()
    client.get("/")
    with client.session_transaction() as sess:
        session_id = sess["sid"]
    job_id = jobs.create_job(session_id, "matrix2map", {})
    conn = db.get_connection()
    try:
        conn.execute(
            "UPDATE jobs SET status = ?, error_message = ? WHERE id = ?",
            (status, error_message, job_id),
        )
        conn.commit()
    finally:
        conn.close()
    return client.get(f"/results/{job_id}").get_data(as_text=True)


def test_a_timeout_result_shows_its_message(monkeypatch, tmp_path):
    page = _results_page_for_status(
        monkeypatch,
        tmp_path,
        "timeout",
        "The job took longer than 1 minute and was stopped.",
    )
    assert "The job took longer than 1 minute and was stopped." in page
    assert "Job is queued or running" not in page


def test_a_terminal_status_without_a_message_names_the_status(monkeypatch, tmp_path):
    page = _results_page_for_status(monkeypatch, tmp_path, "interrupted", None)
    assert "The job ended with status interrupted." in page
    assert "Job is queued or running" not in page


def test_job_status_started_at_is_utc_with_milliseconds(monkeypatch, tmp_path):
    _point_data_at(monkeypatch, tmp_path)
    import re

    from app import create_app, db, jobs

    db.init_db()
    client = create_app().test_client()
    client.get("/")
    with client.session_transaction() as sess:
        session_id = sess["sid"]
    job_id = jobs.create_job(session_id, "validate_csv", {"csv_path": "uploads/a.csv"})
    jobs.claim_next_job()
    body = client.get(f"/api/jobs/{job_id}").get_json()
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", body["started_at"])


def test_fail_and_clean_removes_the_temporary_result_file(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app import db, jobs
    from app.worker import _fail_and_clean

    db.init_db()
    job_id, job = _claimed_job("session-one")
    folder = data / "job-results"
    folder.mkdir(parents=True)
    temporary = folder / f"{job_id}.json.tmp"
    temporary.write_text("{", encoding="utf-8")
    _fail_and_clean(job, "stopped", folder / f"{job_id}.json")
    assert not temporary.exists()
    assert jobs.get_job(job_id)["status"] == "failed"


def test_fail_and_clean_records_an_interrupt(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app import db, jobs
    from app.worker import STOP_MESSAGE, _fail_and_clean

    db.init_db()
    session_id = "session-one"
    job_id, job = _claimed_job(session_id)
    result_file = data / "job-results" / f"{job_id}.json"
    _fail_and_clean(job, STOP_MESSAGE, result_file, status=jobs.STATUS_INTERRUPTED)
    stored = jobs.get_job(job_id)
    assert stored["status"] == "interrupted"
    assert stored["error_code"] is None
    assert stored["error_message"] == STOP_MESSAGE
    assert _failed_log(data, session_id)["status"] == "interrupted"


def test_keyboard_interrupt_stops_the_child(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    import multiprocessing
    import time

    import pytest

    from app import config, db, jobs, worker
    from app.worker import STOP_MESSAGE, execute_job, reset_stop

    monkeypatch.setattr(config, "JOB_KILL_GRACE_SECONDS", 1)
    db.init_db()
    job_id, job = _claimed_job("session-one", "matrix2map")
    partial = data / "sessions" / "session-one" / "results" / job_id / "partial.txt"

    def interrupt(proc, timeout_seconds):
        for _ in range(100):
            if partial.is_file():
                break
            time.sleep(0.05)
        raise KeyboardInterrupt

    monkeypatch.setattr(worker, "_wait_for_child", interrupt)
    try:
        with pytest.raises(KeyboardInterrupt):
            execute_job(job, runner=_worker_targets().sleep_past_timeout, timeout_seconds=30)
        assert multiprocessing.active_children() == []
        failed = jobs.get_job(job_id)
        assert failed["status"] == "interrupted"
        assert failed["error_code"] is None
        assert failed["error_message"] == STOP_MESSAGE
        assert not partial.exists()
    finally:
        for child in multiprocessing.active_children():
            child.terminate()
            child.join(2)
        reset_stop()


def test_ctrl_c_during_join_keeps_a_finished_result(monkeypatch, tmp_path):
    _point_data_at(monkeypatch, tmp_path)
    import multiprocessing

    import pytest

    from app import config, db, jobs
    from app.worker import execute_job, reset_stop

    monkeypatch.setattr(config, "JOB_KILL_GRACE_SECONDS", 1)
    db.init_db()
    job_id, job = _claimed_job("session-one", "validate_csv")
    spawn = multiprocessing.get_context("spawn")
    original_join = spawn.Process.join

    def join_then_interrupt(self, timeout=None):
        original_join(self, timeout)
        if not self.is_alive():
            raise KeyboardInterrupt

    monkeypatch.setattr(spawn.Process, "join", join_then_interrupt)
    try:
        with pytest.raises(KeyboardInterrupt):
            execute_job(job, runner=_worker_targets().finish_ok, timeout_seconds=30)
        finished = jobs.get_job(job_id)
        assert finished["status"] == "finished"
        assert finished["outputs"]["outputs"] == ["ok.csv"]
    finally:
        for child in multiprocessing.active_children():
            child.terminate()
            child.join(2)
        reset_stop()


def test_a_finished_result_is_kept_when_stop_is_requested(monkeypatch, tmp_path):
    _point_data_at(monkeypatch, tmp_path)
    from app import config, db, jobs, worker
    from app.worker import execute_job, request_stop, reset_stop

    monkeypatch.setattr(config, "JOB_KILL_GRACE_SECONDS", 1)
    db.init_db()
    job_id, job = _claimed_job("session-one", "validate_csv")

    def wait(proc, timeout_seconds):
        proc.join(timeout_seconds)
        request_stop()
        return "finished"

    monkeypatch.setattr(worker, "_wait_for_child", wait)
    try:
        execute_job(job, runner=_worker_targets().finish_ok, timeout_seconds=30)
        finished = jobs.get_job(job_id)
        assert finished["status"] == "finished"
        assert finished["error_message"] is None
    finally:
        reset_stop()


def test_sigterm_to_the_child_is_interrupted(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    import multiprocessing
    import signal
    import threading
    import time

    from app import config, db, jobs
    from app.worker import STOP_MESSAGE, execute_job, request_stop, reset_stop

    monkeypatch.setattr(config, "JOB_KILL_GRACE_SECONDS", 1)
    db.init_db()
    session_id = "session-one"
    job_id, job = _claimed_job(session_id, "matrix2map")
    waiting = jobs.create_job(session_id, "validate_csv", {"csv_path": "uploads/b.csv"})
    partial = data / "sessions" / session_id / "results" / job_id / "partial.txt"

    def stop_the_child():
        for _ in range(100):
            if partial.is_file():
                break
            time.sleep(0.05)
        request_stop()
        for child in multiprocessing.active_children():
            os.kill(child.pid, signal.SIGTERM)

    threading.Thread(target=stop_the_child, daemon=True).start()
    try:
        execute_job(job, runner=_worker_targets().sleep_past_timeout, timeout_seconds=30)
        assert multiprocessing.active_children() == []
        failed = jobs.get_job(job_id)
        assert failed["status"] == "interrupted"
        assert failed["error_code"] is None
        assert failed["error_message"] == STOP_MESSAGE
        assert not partial.exists()
        assert jobs.get_job(waiting)["status"] == "queued"
    finally:
        for child in multiprocessing.active_children():
            child.terminate()
            child.join(2)
        reset_stop()


def test_shutdown_interrupts_the_current_job_and_leaves_the_queue(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    import multiprocessing
    import threading
    import time

    from app import config, db, jobs
    from app.worker import STOP_MESSAGE, execute_job, request_stop, reset_stop

    monkeypatch.setattr(config, "JOB_KILL_GRACE_SECONDS", 1)
    db.init_db()
    session_id = "session-one"
    job_id, job = _claimed_job(session_id, "matrix2map")
    waiting = jobs.create_job(session_id, "validate_csv", {"csv_path": "uploads/b.csv"})
    partial = data / "sessions" / session_id / "results" / job_id / "partial.txt"

    def ask_to_stop():
        for _ in range(100):
            if partial.is_file():
                break
            time.sleep(0.05)
        request_stop()

    threading.Thread(target=ask_to_stop, daemon=True).start()
    try:
        execute_job(job, runner=_worker_targets().sleep_past_timeout, timeout_seconds=30)
        assert multiprocessing.active_children() == []
        failed = jobs.get_job(job_id)
        assert failed["status"] == "interrupted"
        assert failed["error_code"] is None
        assert failed["error_message"] == STOP_MESSAGE
        assert not partial.exists()
        assert jobs.get_job(waiting)["status"] == "queued"
    finally:
        for child in multiprocessing.active_children():
            child.terminate()
            child.join(2)
        reset_stop()


def test_a_second_worker_lock_fails_until_the_first_releases(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.worker import acquire_worker_lock, release_worker_lock

    path = data / "worker.lock"
    first = acquire_worker_lock(path)
    assert first is not None
    assert acquire_worker_lock(path) is None
    first.seek(0)
    assert first.read().strip() == str(os.getpid())
    with open(path, encoding="utf-8") as reader:
        assert reader.read().strip() == str(os.getpid())
    release_worker_lock(first)

    second = acquire_worker_lock(path)
    assert second is not None
    release_worker_lock(second)


def _set_old(path: Path, when: datetime) -> None:
    stamp = when.timestamp()
    os.utime(path, (stamp, stamp))


def _age_jobs(session_id: str, when: datetime, status: str | None = None) -> None:
    from app import db

    text = when.isoformat()
    conn = db.get_connection()
    try:
        if status is None:
            conn.execute(
                "UPDATE jobs SET created_at = ?, started_at = ?, finished_at = ? "
                "WHERE session_id = ?",
                (text, text, text, session_id),
            )
        else:
            conn.execute(
                "UPDATE jobs SET created_at = ?, started_at = ?, finished_at = ?, status = ? "
                "WHERE session_id = ?",
                (text, text, text, status, session_id),
            )
        conn.commit()
    finally:
        conn.close()


def test_cleanup_deletes_idle_sessions_and_keeps_the_rest(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app import db, jobs
    from app.retention import cleanup_expired_sessions

    db.init_db()
    old = datetime.now(timezone.utc) - timedelta(days=8)
    sample = data / "sample"
    sample.mkdir(parents=True, exist_ok=True)
    kept_sample = sample / "keep.txt"
    kept_sample.write_text("sample", encoding="utf-8")

    def make_session(session_id: str) -> Path:
        folder = data / "sessions" / session_id
        (folder / "uploads").mkdir(parents=True)
        (folder / "uploads" / "file.csv").write_text("a\n1\n", encoding="utf-8")
        return folder

    idle = make_session("idle-session")
    jobs.mark_finished(
        jobs.create_job("idle-session", "validate_csv", {"csv_path": "uploads/file.csv"}),
        [],
        {},
    )
    _age_jobs("idle-session", old)
    for path in [idle, *idle.rglob("*")]:
        _set_old(path, old)

    recent = make_session("recent-session")
    jobs.mark_finished(
        jobs.create_job("recent-session", "validate_csv", {"csv_path": "uploads/file.csv"}),
        [],
        {},
    )

    queued = make_session("queued-session")
    jobs.create_job("queued-session", "validate_csv", {"csv_path": "uploads/file.csv"})
    _age_jobs("queued-session", old, status="queued")
    for path in [queued, *queued.rglob("*")]:
        _set_old(path, old)

    seen = make_session("seen-session")
    jobs.mark_finished(
        jobs.create_job("seen-session", "validate_csv", {"csv_path": "uploads/file.csv"}),
        [],
        {},
    )
    _age_jobs("seen-session", old)
    for path in [seen, *seen.rglob("*")]:
        _set_old(path, old)
    last_seen = seen / ".last_seen"
    last_seen.write_text("seen", encoding="utf-8")
    for path in [seen, *seen.rglob("*")]:
        if path != last_seen:
            _set_old(path, old)

    uploads_only = make_session("uploads-only")
    for path in [uploads_only, *uploads_only.rglob("*")]:
        _set_old(path, old)

    fresh_upload = make_session("fresh-upload")

    removed = set(cleanup_expired_sessions())

    assert "idle-session" in removed
    assert not idle.exists()
    conn = db.get_connection()
    try:
        idle_rows = conn.execute(
            "SELECT id FROM jobs WHERE session_id = 'idle-session'"
        ).fetchall()
        queued_rows = conn.execute(
            "SELECT status FROM jobs WHERE session_id = 'queued-session'"
        ).fetchall()
    finally:
        conn.close()
    assert idle_rows == []
    assert recent.is_dir()
    assert "recent-session" not in removed
    assert queued.is_dir()
    assert queued_rows[0]["status"] == "queued"
    assert seen.is_dir()
    assert "seen-session" not in removed
    assert not uploads_only.exists()
    assert "uploads-only" in removed
    assert fresh_upload.is_dir()
    assert kept_sample.is_file()
    assert (data / "trajmap.db").is_file()


def test_help_shows_the_configured_retention(monkeypatch, tmp_path):
    _point_data_at(monkeypatch, tmp_path)
    from app import config, create_app

    monkeypatch.setattr(config, "SESSION_RETENTION_DAYS", 12)
    page = create_app().test_client().get("/help").get_data(as_text=True)
    assert "12 days without activity" in page


def test_the_cookie_lifetime_matches_retention(monkeypatch, tmp_path):
    _point_data_at(monkeypatch, tmp_path)
    from datetime import timedelta

    from app import config, create_app

    app = create_app()
    assert app.config["PERMANENT_SESSION_LIFETIME"] == timedelta(days=config.SESSION_RETENTION_DAYS)


def test_a_request_touches_last_seen_only_when_the_directory_exists(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app import create_app

    client = create_app().test_client()
    client.get("/")
    with client.session_transaction() as sess:
        session_id = sess["sid"]
    folder = data / "sessions" / session_id
    assert not folder.exists()

    folder.mkdir(parents=True)
    client.get("/")
    assert (folder / ".last_seen").is_file()


def test_last_seen_skips_static_files_and_a_fresh_marker(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from datetime import datetime, timedelta, timezone

    from app import create_app

    client = create_app().test_client()
    client.get("/")
    with client.session_transaction() as sess:
        session_id = sess["sid"]
    folder = data / "sessions" / session_id
    folder.mkdir(parents=True)
    marker = folder / ".last_seen"
    marker.write_text("fresh", encoding="utf-8")
    recent = datetime.now(timezone.utc) - timedelta(minutes=1)
    _set_old(marker, recent)
    recent_stamp = marker.stat().st_mtime

    client.get("/static/style.css")
    client.get("/")
    assert marker.read_text(encoding="utf-8") == "fresh"
    assert marker.stat().st_mtime == recent_stamp

    stale = datetime.now(timezone.utc) - timedelta(minutes=11)
    _set_old(marker, stale)
    stale_stamp = marker.stat().st_mtime
    client.get("/")
    assert marker.read_text(encoding="utf-8") != "fresh"
    assert marker.stat().st_mtime > stale_stamp


def test_repeated_claim_errors_back_off_and_then_reset(monkeypatch, tmp_path):
    _point_data_at(monkeypatch, tmp_path)
    import sqlite3

    import pytest

    from app import config, db, worker
    from app.worker import reset_stop, run_once

    monkeypatch.setattr(config, "WORKER_POLL_INTERVAL_SECONDS", 2)
    db.init_db()
    worker._error_streak = 0
    clock = {"now": 0.0}
    slept = []

    def fake_monotonic():
        return clock["now"]

    def fake_sleep(seconds):
        slept.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(worker.time, "monotonic", fake_monotonic)
    monkeypatch.setattr(worker.time, "sleep", fake_sleep)

    def fail_claim():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(worker.jobs, "claim_next_job", fail_claim)
    totals = []
    try:
        for _ in range(3):
            before = len(slept)
            assert run_once() is True
            totals.append(sum(slept[before:]))
        assert totals == [2, 4, 8]
        assert all(slice_ <= 1 for slice_ in slept)

        monkeypatch.setattr(worker.jobs, "claim_next_job", lambda: None)
        before = len(slept)
        assert run_once() is False
        assert slept[before:] == []

        monkeypatch.setattr(worker.jobs, "claim_next_job", fail_claim)
        before = len(slept)
        assert run_once() is True
        assert sum(slept[before:]) == 2

        def interrupt():
            raise KeyboardInterrupt

        monkeypatch.setattr(worker.jobs, "claim_next_job", interrupt)
        before = len(slept)
        with pytest.raises(KeyboardInterrupt):
            run_once()
        assert slept[before:] == []
    finally:
        worker._error_streak = 0
        reset_stop()


def test_a_worker_iteration_fails_one_job_and_runs_the_next(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    import sqlite3

    from app import db, jobs, worker
    from app.job_runner import UNEXPECTED_MESSAGE
    from app.worker import run_once

    db.init_db()
    session_id = "session-one"
    uploads = data / "sessions" / session_id / "uploads"
    uploads.mkdir(parents=True)
    (uploads / "a.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (uploads / "b.csv").write_text("a,b\n3,4\n", encoding="utf-8")
    first = jobs.create_job(session_id, "validate_csv", {"csv_path": "uploads/a.csv"})
    second = jobs.create_job(session_id, "validate_csv", {"csv_path": "uploads/b.csv"})
    real = jobs.mark_finished
    calls = {"n": 0}

    def fail_once(job_id, outputs, metadata):
        calls["n"] += 1
        if calls["n"] == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(job_id, outputs, metadata)

    monkeypatch.setattr(worker.jobs, "mark_finished", fail_once)
    assert run_once() is True
    failed = jobs.get_job(first)
    assert failed["status"] == "failed"
    assert failed["error_message"] == UNEXPECTED_MESSAGE

    assert run_once() is True
    assert jobs.get_job(second)["status"] == "finished"


def test_an_unreadable_result_file_is_ignored(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.worker import _read_result

    folder = data / "job-results"
    folder.mkdir(parents=True)
    listing = folder / "list.json"
    listing.write_text("[1, 2]", encoding="utf-8")
    assert _read_result(listing) is None
    assert not listing.exists()

    broken = folder / "broken.json"
    broken.write_bytes(b"\xff")
    assert _read_result(broken) is None


def test_cleanup_drops_rows_for_a_missing_session_folder(monkeypatch, tmp_path):
    _point_data_at(monkeypatch, tmp_path)
    import sqlite3

    from app import db, jobs
    from app import retention
    from app.retention import cleanup_expired_sessions

    db.init_db()
    session_id = "missing-session"
    finished = jobs.create_job(session_id, "validate_csv", {"csv_path": "uploads/a.csv"})
    jobs.mark_finished(finished, [], {})
    queued = jobs.create_job(session_id, "validate_csv", {"csv_path": "uploads/b.csv"})
    running = jobs.create_job(session_id, "validate_csv", {"csv_path": "uploads/c.csv"})
    connection = db.get_connection()
    try:
        connection.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (running,))
        connection.commit()
    finally:
        connection.close()
    real_delete = retention.delete_session_jobs

    def fail_once(target):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(retention, "delete_session_jobs", fail_once)
    cleanup_expired_sessions()
    assert jobs.get_job(finished)["status"] == "finished"
    assert jobs.get_job(queued)["status"] == "queued"
    assert jobs.get_job(running)["status"] == "running"

    monkeypatch.setattr(retention, "delete_session_jobs", real_delete)
    cleanup_expired_sessions()
    assert jobs.get_job(finished) is None
    assert jobs.get_job(queued)["status"] == "queued"
    assert jobs.get_job(running)["status"] == "running"


def test_cleanup_keeps_a_session_that_becomes_active(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from datetime import datetime, timedelta, timezone

    from app import db, jobs
    from app import retention
    from app.retention import cleanup_expired_sessions

    db.init_db()
    old = datetime.now(timezone.utc) - timedelta(days=8)
    folder = data / "sessions" / "racy-session"
    (folder / "uploads").mkdir(parents=True)
    (folder / "uploads" / "file.csv").write_text("a\n1\n", encoding="utf-8")
    job_id = jobs.create_job("racy-session", "validate_csv", {"csv_path": "uploads/file.csv"})
    jobs.mark_finished(job_id, [], {})
    _age_jobs("racy-session", old)
    for path in [folder, *folder.rglob("*")]:
        _set_old(path, old)

    seen = {}
    real = retention.session_has_active_job

    def become_active(session_id):
        seen[session_id] = seen.get(session_id, 0) + 1
        if session_id == "racy-session" and seen[session_id] >= 2:
            return True
        return real(session_id)

    monkeypatch.setattr(retention, "session_has_active_job", become_active)
    assert "racy-session" not in cleanup_expired_sessions()
    assert folder.is_dir()
    assert jobs.get_job(job_id)["status"] == "finished"


def test_a_session_that_cannot_be_deleted_is_skipped(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from datetime import datetime, timedelta, timezone

    from app import db, jobs
    from app import retention
    from app.retention import cleanup_expired_sessions
    from app.worker import cleanup_if_due

    db.init_db()
    old = datetime.now(timezone.utc) - timedelta(days=8)

    def make_old(session_id: str):
        folder = data / "sessions" / session_id
        (folder / "uploads").mkdir(parents=True)
        (folder / "uploads" / "file.csv").write_text("a\n1\n", encoding="utf-8")
        jobs.mark_finished(
            jobs.create_job(session_id, "validate_csv", {"csv_path": "uploads/file.csv"}),
            [],
            {},
        )
        _age_jobs(session_id, old)
        for path in [folder, *folder.rglob("*")]:
            _set_old(path, old)
        return folder

    stuck = make_old("stuck-session")
    gone = make_old("gone-session")
    real_rmtree = retention.shutil.rmtree

    def refuse_stuck(path, *args, **kwargs):
        if Path(path).name == "stuck-session":
            raise OSError("directory is in use")
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(retention.shutil, "rmtree", refuse_stuck)
    removed = cleanup_expired_sessions()
    assert "stuck-session" not in removed
    assert stuck.is_dir()
    assert "gone-session" in removed
    assert not gone.is_dir()
    conn = db.get_connection()
    try:
        stuck_rows = conn.execute(
            "SELECT id FROM jobs WHERE session_id = 'stuck-session'"
        ).fetchall()
        gone_rows = conn.execute(
            "SELECT id FROM jobs WHERE session_id = 'gone-session'"
        ).fetchall()
    finally:
        conn.close()
    assert len(stuck_rows) == 1
    assert gone_rows == []

    def explode(*_args, **_kwargs):
        raise RuntimeError("cleanup exploded")

    monkeypatch.setattr(retention, "cleanup_expired_sessions", explode)
    cleanup_if_due(force=True)
