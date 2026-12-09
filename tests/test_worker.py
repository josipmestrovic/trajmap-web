"""Worker lifecycle: interrupted jobs, the child process, timeout, and cleanup.

run_forever is not called here. It loops, takes the lock, and handles signals.
"""

from pathlib import Path


def _point_data_at(monkeypatch, tmp_path):
    from app import config

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SESSIONS_DIR", data / "sessions")
    monkeypatch.setattr(config, "SAMPLE_DIR", data / "sample")
    monkeypatch.setattr(config, "DB_PATH", data / "trajmap.db")
    return data


def test_jobs_left_running_fail_when_the_worker_starts(monkeypatch, tmp_path):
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
    assert failed["status"] == "failed"
    assert failed["error_message"] == (
        "The server restarted while this job was running. Please run it again."
    )
    assert jobs.get_job(queued)["status"] == "queued"
    assert not partial.exists()
    assert Path(data / "trajmap.db").is_file()
