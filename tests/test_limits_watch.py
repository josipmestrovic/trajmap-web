"""Workspace size while a job runs.

The session log is not part of the workspace. A symlink and a missing file
are not counted. The same resolved path counts once. A parent matrix counts
when the child names that job.
"""

import os
import sys
from pathlib import Path

import pytest


def _job(session_id: str, function: str, params: dict) -> dict:
    from app import db, jobs

    db.init_db()
    job_id = jobs.create_job(session_id, function, params)
    return jobs.get_job(job_id)


def test_the_same_input_path_counts_once():
    from app import config
    from app.limits_watch import workspace_bytes

    session_id = "session-one"
    upload = config.SESSIONS_DIR / session_id / "uploads"
    upload.mkdir(parents=True)
    (upload / "same.pdb").write_bytes(b"x" * 100)
    job = _job(
        session_id,
        "preprocess",
        {"topology_path": "uploads/same.pdb", "trajectory_path": "uploads/same.pdb"},
    )
    assert workspace_bytes(job) == 100


def test_a_child_counts_the_parent_matrix():
    from app import config, jobs
    from app.limits_watch import workspace_bytes

    parent = _job("parent-session", "matrix2map", {"csv_path": "uploads/a.csv"})
    matrix = config.SESSIONS_DIR / "parent-session" / "results" / parent["id"]
    matrix.mkdir(parents=True)
    (matrix / "matrix.csv").write_bytes(b"m" * 50)
    child = _job("child-session", "shift", {"csv_from_job": parent["id"]})
    assert jobs.get_job(parent["id"])["session_id"] != child["session_id"]
    assert workspace_bytes(child) == 50


def test_a_symlink_and_a_missing_file_are_skipped(monkeypatch):
    from app import config
    from app.limits_watch import workspace_bytes

    session_id = "session-one"
    upload = config.SESSIONS_DIR / session_id / "uploads"
    upload.mkdir(parents=True)
    target = upload / "real.xtc"
    target.write_bytes(b"x" * 40)
    link = upload / "link.xtc"
    try:
        link.symlink_to(target)
    except OSError:
        link.write_bytes(b"x" * 40)
        real = Path.is_symlink

        def fake(self):
            if self.name == "link.xtc":
                return True
            return real(self)

        monkeypatch.setattr(Path, "is_symlink", fake)
    job = _job(
        session_id,
        "preprocess",
        {"topology_path": "uploads/gone.pdb", "trajectory_path": "uploads/link.xtc"},
    )
    assert workspace_bytes(job) == 0


def test_the_session_log_is_not_part_of_the_workspace():
    from app import config
    from app.limits_watch import workspace_bytes

    session_id = "session-one"
    folder = config.SESSIONS_DIR / session_id
    folder.mkdir(parents=True)
    (folder / "session.json").write_bytes(b"s" * 10_000)
    job = _job(session_id, "validate_csv", {"csv_path": "uploads/a.csv"})
    assert workspace_bytes(job) == 0


def test_workspace_over_the_limit_is_an_event(monkeypatch):
    from app import config
    from app.limits_watch import workspace_bytes, workspace_watcher

    monkeypatch.setattr(config, "MAX_JOB_WORKSPACE_MIB", 1)
    session_id = "session-one"
    upload = config.SESSIONS_DIR / session_id / "uploads"
    upload.mkdir(parents=True)
    (upload / "a.csv").write_bytes(b"0" * (1024 * 1024 + 1))
    job = _job(session_id, "matrix2map", {"csv_path": "uploads/a.csv"})
    assert workspace_bytes(job) > 1024 * 1024
    event = workspace_watcher(job)
    assert event is not None
    assert event.kind == "workspace"
    assert event.limit_value == 1


def test_a_job_over_the_workspace_limit_is_resource_limit(monkeypatch, tmp_path):
    from app import config, db, jobs
    from app.worker import execute_job

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SESSIONS_DIR", data / "sessions")
    monkeypatch.setattr(config, "DB_PATH", data / "trajmap.db")
    monkeypatch.setattr(config, "MAX_JOB_WORKSPACE_MIB", 1)
    db.init_db()
    session_id = "session-one"
    job_id = jobs.create_job(session_id, "matrix2map", {"csv_path": "uploads/a.csv"})
    jobs.claim_next_job()
    job = jobs.get_job(job_id)
    upload = data / "sessions" / session_id / "uploads"
    upload.mkdir(parents=True)
    (upload / "a.csv").write_bytes(b"0" * (1024 * 1024 + 1))
    tests_dir = str(Path(__file__).resolve().parent)
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)
    import worker_targets

    execute_job(job, runner=worker_targets.sleep_past_timeout, timeout_seconds=30)
    stored = jobs.get_job(job_id)
    assert stored["status"] == "resource_limit"
    assert stored["error_code"] == "workspace"
    assert stored["error_message"] == (
        "The job exceeded its storage limit of 1 MiB and was stopped."
    )
    assert not (data / "sessions" / session_id / "results" / job_id).exists()
    assert (upload / "a.csv").is_file()


def test_low_free_space_is_a_disk_event(monkeypatch):
    from app import config
    from app.limits_watch import disk_watcher, limit_message

    monkeypatch.setattr("app.limits_watch.free_disk_bytes", lambda: 0)
    monkeypatch.setattr(config, "MIN_FREE_DISK_GIB", 2)
    event = disk_watcher()
    assert event is not None
    assert event.kind == "disk"
    assert event.limit_value == 2
    assert limit_message(event.kind, event.limit_value) == (
        "disk",
        "The job was stopped because less than 2 GiB was free on the data disk.",
    )


def test_enough_free_space_is_not_an_event(monkeypatch):
    from app.limits_watch import disk_watcher

    monkeypatch.setattr("app.limits_watch.free_disk_bytes", lambda: 2**62)
    assert disk_watcher() is None


def test_a_disk_check_that_raises_is_not_an_event(monkeypatch):
    from app.limits_watch import disk_watcher

    def broken():
        raise OSError("disk unreadable")

    monkeypatch.setattr("app.limits_watch.free_disk_bytes", broken)
    assert disk_watcher() is None


def test_rss_sums_one_process_group(monkeypatch, tmp_path):
    from app import config
    from app.limits_watch import memory_watcher, rss_bytes

    root = tmp_path / "proc"
    (root / "10").mkdir(parents=True)
    (root / "10" / "status").write_text("Name:\tchild\nVmRSS:\t2048 kB\n", encoding="utf-8")
    (root / "11").mkdir()
    (root / "11" / "status").write_text("VmRSS:\t50 kB\n", encoding="utf-8")
    (root / "12").mkdir()
    (root / "12" / "status").write_text("VmRSS:\t999 kB\n", encoding="utf-8")
    (root / "note").mkdir()

    def fake_getpgid(pid):
        if pid == 11:
            raise ProcessLookupError
        if pid == 12:
            return 99
        return 10

    monkeypatch.setattr("app.limits_watch.os.getpgid", fake_getpgid, raising=False)
    assert rss_bytes(10, root) == 2048 * 1024
    monkeypatch.setattr(config, "JOB_MEMORY_LIMIT_MIB", 1)

    class Proc:
        pid = 10

    event = memory_watcher(Proc(), proc_root=root)
    assert event is not None
    assert event.kind == "memory"
    assert event.limit_value == 1


def test_memory_watcher_is_quiet_without_proc(tmp_path):
    from app.limits_watch import memory_watcher, rss_bytes

    class Proc:
        pid = 10

    missing = tmp_path / "missing"
    assert rss_bytes(10, missing) is None
    assert memory_watcher(Proc(), proc_root=missing) is None


@pytest.mark.skipif(os.name == "nt", reason="process groups and /proc exist on Linux")
def test_a_job_over_the_memory_limit_is_resource_limit(monkeypatch, tmp_path):
    from app import config, db, jobs
    from app.worker import execute_job

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SESSIONS_DIR", data / "sessions")
    monkeypatch.setattr(config, "DB_PATH", data / "trajmap.db")
    monkeypatch.setattr(config, "JOB_MEMORY_LIMIT_MIB", 1)
    db.init_db()
    session_id = "session-one"
    job_id = jobs.create_job(session_id, "matrix2map", {"csv_path": "uploads/a.csv"})
    jobs.claim_next_job()
    job = jobs.get_job(job_id)
    tests_dir = str(Path(__file__).resolve().parent)
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)
    import worker_targets

    execute_job(job, runner=worker_targets.hold_memory, timeout_seconds=30)
    stored = jobs.get_job(job_id)
    assert stored["status"] == "resource_limit"
    assert stored["error_code"] == "memory"
    assert stored["error_message"] == (
        "The job exceeded the memory limit of 1 MiB and was stopped."
    )
    assert not (data / "sessions" / session_id / "results" / job_id).exists()


def test_a_workspace_cap_at_or_below_the_job_input_cap_refuses_to_start(monkeypatch):
    from app import config

    monkeypatch.setattr(config, "MAX_JOB_INPUT_MIB", 4096)
    for workspace in (4096, 100):
        monkeypatch.setattr(config, "MAX_JOB_WORKSPACE_MIB", workspace)
        with pytest.raises(RuntimeError, match="TRAJMAP_MAX_JOB_WORKSPACE_MIB"):
            config.check_settings()
