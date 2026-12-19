"""Expired jobs are deleted with their files. Session cleanup uses file times, not directory times."""

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest


def _point_data_at(monkeypatch, tmp_path):
    from app import config

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SESSIONS_DIR", data / "sessions")
    monkeypatch.setattr(config, "DB_PATH", data / "trajmap.db")
    return data


def _ready(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app import db

    db.init_db()
    return data


def _session(data: Path, session_id: str) -> Path:
    folder = data / "sessions" / session_id
    (folder / "uploads").mkdir(parents=True)
    (folder / "results").mkdir(parents=True)
    return folder


def _age(folder: Path, when: datetime) -> None:
    stamp = when.timestamp()
    for path in [folder, *folder.rglob("*")]:
        os.utime(path, (stamp, stamp))


_PAST = "2000-01-01T00:00:00+00:00"
_FUTURE = "2099-01-01T00:00:00+00:00"
_NOW = datetime(2026, 6, 1, tzinfo=timezone.utc)
_SESSION_A = "ab" * 16
_SESSION_B = "cd" * 16


def test_an_expired_queued_job_is_deleted_and_does_not_keep_the_session(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import run_cleanup

    folder = _session(data, _SESSION_A)
    job_id = jobs.create_job(
        _SESSION_A, "matrix2map", {"csv_path": "uploads/a.csv"}, expires_at=_PAST
    )
    (folder / "uploads" / "a.csv").write_text("a\n1\n", encoding="utf-8")
    result = folder / "results" / job_id
    result.mkdir()
    (result / "matrix.csv").write_text("m\n", encoding="utf-8")
    (result / "traj2pdb_output.pdb").write_text("pdb\n", encoding="utf-8")
    (folder / "session.json").write_text("{}\n", encoding="utf-8")
    handoff = data / "job-results"
    handoff.mkdir()
    (handoff / f"{job_id}.json").write_text("{}", encoding="utf-8")
    _age(folder, _NOW - timedelta(days=8))
    assert jobs.get_job(job_id) is not None

    assert run_cleanup(_NOW) == [job_id]
    assert jobs.get_job(job_id) is None
    assert not (folder / "uploads" / "a.csv").exists()
    assert not (folder / "results" / job_id).exists()
    assert not (handoff / f"{job_id}.json").exists()
    assert not folder.exists()


def test_a_fractional_second_expiry_is_deleted(monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import expire_jobs

    moment = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
    job_id = jobs.create_job(
        _SESSION_A,
        "matrix2map",
        {},
        expires_at="2026-12-14T10:00:00.000000+00:00",
    )
    assert expire_jobs(moment) == [job_id]
    assert jobs.get_job(job_id) is None


def test_a_missing_expiry_is_not_deleted(monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path)
    from app import db, jobs
    from app.retention import expire_jobs

    job_id = jobs.create_job(_SESSION_A, "matrix2map", {})
    conn = db.get_connection()
    try:
        conn.execute("UPDATE jobs SET expires_at = NULL WHERE id = ?", (job_id,))
        conn.commit()
    finally:
        conn.close()
    assert expire_jobs(_NOW) == []
    assert jobs.get_job(job_id)["status"] == "queued"


def test_a_shared_upload_is_kept_only_for_the_same_session(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import expire_jobs

    folder_a = _session(data, _SESSION_A)
    folder_b = _session(data, _SESSION_B)
    (folder_a / "uploads" / "a.csv").write_text("a\n", encoding="utf-8")
    (folder_a / "uploads" / "only.csv").write_text("o\n", encoding="utf-8")
    (folder_b / "uploads" / "only.csv").write_text("b\n", encoding="utf-8")
    expired = jobs.create_job(
        _SESSION_A,
        "matrix_average",
        {"csv_paths": ["uploads/a.csv", "uploads/only.csv"]},
        expires_at=_PAST,
    )
    jobs.create_job(
        _SESSION_A,
        "matrix2map",
        {"csv_path": "uploads\\a.csv"},
        expires_at=_FUTURE,
    )
    jobs.create_job(
        _SESSION_B,
        "matrix2map",
        {"csv_path": "uploads/only.csv"},
        expires_at=_FUTURE,
    )

    assert expire_jobs(_NOW) == [expired]
    assert (folder_a / "uploads" / "a.csv").is_file()
    assert not (folder_a / "uploads" / "only.csv").exists()
    assert (folder_b / "uploads" / "only.csv").is_file()


def test_a_reused_matrix_is_deleted_when_the_job_that_kept_it_expires(
    monkeypatch, tmp_path
):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import expire_jobs

    folder = _session(data, _SESSION_A)
    owner = jobs.create_job(_SESSION_A, "preprocess", {}, expires_at=_PAST)
    matrix = folder / "results" / owner
    matrix.mkdir()
    (matrix / "matrix.csv").write_text("m\n", encoding="utf-8")
    user = jobs.create_job(
        _SESSION_A,
        "matrix2map",
        {"csv_path": f"results/{owner}/matrix.csv"},
        expires_at=_FUTURE,
    )

    assert expire_jobs(_NOW) == [owner]
    assert (matrix / "matrix.csv").is_file()
    assert jobs.get_job(user) is not None

    conn_expiry = _PAST
    from app import db

    conn = db.get_connection()
    try:
        conn.execute(
            "UPDATE jobs SET expires_at = ? WHERE id = ?", (conn_expiry, user)
        )
        conn.commit()
    finally:
        conn.close()
    assert expire_jobs(_NOW) == [user]
    assert not matrix.exists()
    assert jobs.get_job(owner) is None


def test_a_running_job_past_expiry_is_kept(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import expire_jobs

    folder = _session(data, _SESSION_A)
    job_id = jobs.create_job(
        _SESSION_A, "matrix2map", {"csv_path": "uploads/a.csv"}, expires_at=_PAST
    )
    (folder / "uploads" / "a.csv").write_text("a\n", encoding="utf-8")
    jobs.claim_next_job(now=datetime(1999, 1, 1, tzinfo=timezone.utc))
    assert expire_jobs(_NOW) == []
    assert jobs.get_job(job_id)["status"] == "running"
    assert (folder / "uploads" / "a.csv").is_file()


def test_a_running_render_keeps_the_matrix_and_the_upload(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import db, jobs
    from app.renders import claim_next_render, request_render
    from app.retention import expire_jobs, sweep_orphan_uploads

    folder = _session(data, _SESSION_A)
    parent = jobs.create_job(_SESSION_A, "preprocess", {}, expires_at=_PAST)
    matrix = folder / "results" / parent
    matrix.mkdir()
    (matrix / "matrix.csv").write_text("m\n", encoding="utf-8")
    jobs.mark_finished(parent, ["matrix.csv"], {})
    child = jobs.create_job(
        _SESSION_A,
        "shift",
        {"csv_from_job": parent},
        parent_job_id=parent,
        expires_at=_FUTURE,
    )
    jobs.mark_finished(child, ["shift.csv", "graph.png"], {})
    upload = folder / "uploads" / "own.csv"
    upload.write_text("c\n", encoding="utf-8")
    direct = jobs.create_job(
        _SESSION_A, "matrix2map", {"csv_path": "uploads/own.csv"}, expires_at=_FUTURE
    )
    jobs.mark_finished(direct, ["map.png"], {})
    other = jobs.create_job(
        _SESSION_A, "matrix2map", {"csv_path": "uploads/own.csv"}, expires_at=_PAST
    )
    jobs.mark_finished(other, ["map.png"], {})
    request_render(child, {"title": "Child"})
    request_render(direct, {"title": "Direct"})
    assert claim_next_render()["job_id"] == child
    assert claim_next_render()["job_id"] == direct
    conn = db.get_connection()
    try:
        conn.execute(
            "UPDATE jobs SET expires_at = ? WHERE id IN (?, ?)",
            (_PAST, child, direct),
        )
        conn.commit()
    finally:
        conn.close()
    _age(upload, datetime(2000, 1, 1, tzinfo=timezone.utc))

    assert expire_jobs(_NOW) == [other]
    assert sweep_orphan_uploads(_NOW) == []
    assert jobs.get_job(parent) is not None
    assert jobs.get_job(child) is not None
    assert jobs.get_job(direct) is not None
    assert jobs.get_job(other) is None
    assert (matrix / "matrix.csv").is_file()
    assert upload.is_file()


def test_dry_run_lists_the_job_and_deletes_nothing(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import run_cleanup

    folder = _session(data, _SESSION_A)
    job_id = jobs.create_job(
        _SESSION_A, "matrix2map", {"csv_path": "uploads/a.csv"}, expires_at=_PAST
    )
    upload = folder / "uploads" / "a.csv"
    upload.write_text("a\n", encoding="utf-8")
    report = run_cleanup(_NOW, dry_run=True)
    assert report["jobs"] == [job_id]
    assert "uploads/a.csv" in report["uploads"]
    assert upload.is_file()
    assert jobs.get_job(job_id) is not None
    assert run_cleanup(_NOW) == [job_id]
    assert jobs.get_job(job_id) is None


def test_a_second_run_changes_nothing(monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import expire_jobs

    job_id = jobs.create_job(_SESSION_A, "matrix2map", {}, expires_at=_PAST)
    assert expire_jobs(_NOW) == [job_id]
    assert expire_jobs(_NOW) == []
    assert jobs.get_job(job_id) is None
    from app import db

    conn = db.get_connection()
    try:
        count = conn.execute("SELECT COUNT(*) FROM tombstones").fetchone()[0]
    finally:
        conn.close()
    assert count == 1


def test_a_file_that_cannot_be_deleted_leaves_the_row(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import db, jobs
    from app.retention import expire_jobs

    folder = _session(data, _SESSION_A)
    job_id = jobs.create_job(_SESSION_A, "preprocess", {}, expires_at=_PAST)
    result = folder / "results" / job_id
    result.mkdir()
    matrix = result / "matrix.csv"
    matrix.write_text("m\n", encoding="utf-8")

    def fail_unlink(self, *args, **kwargs):
        if self.name == "matrix.csv":
            raise OSError("busy")
        return os.unlink(self)

    monkeypatch.setattr(Path, "unlink", fail_unlink)
    assert expire_jobs(_NOW) == []
    assert jobs.get_job(job_id) is not None
    assert matrix.is_file()


def test_deleting_a_job_records_only_the_hash_of_its_token(monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path)
    from app import db, jobs
    from app.result_view import build_result
    from app.retention import expire_jobs

    job_id = jobs.create_job(_SESSION_A, "matrix2map", {}, expires_at=_PAST)
    token = jobs.get_job(job_id)["token"]
    assert expire_jobs(_NOW) == [job_id]
    conn = db.get_connection()
    try:
        row = conn.execute(
            "SELECT token_hash, expired_at, deleted_at FROM tombstones"
        ).fetchone()
    finally:
        conn.close()
    assert row["token_hash"] == jobs.token_hash(token)
    assert token not in row["token_hash"]
    assert token not in row["expired_at"]
    assert token not in row["deleted_at"]
    assert build_result(token) == {"status": "expired", "outputs": []}


def test_a_job_with_no_token_is_deleted_without_a_tombstone(monkeypatch, tmp_path, caplog):
    import logging

    data = _ready(monkeypatch, tmp_path)
    from app import db, jobs
    from app.retention import expire_jobs

    folder = _session(data, _SESSION_A)
    job_id = "ef" * 16
    (folder / "uploads" / "a.csv").write_text("a\n", encoding="utf-8")
    conn = db.get_connection()
    try:
        conn.execute(
            "INSERT INTO jobs ("
            "id, session_id, function, params_json, status, created_at, token, expires_at"
            ") VALUES (?, ?, 'matrix2map', ?, 'queued', ?, NULL, ?)",
            (
                job_id,
                _SESSION_A,
                '{"csv_path": "uploads/a.csv"}',
                "2026-01-01T00:00:00+00:00",
                _PAST,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    caplog.set_level(logging.WARNING, logger="trajmap.retention")
    assert expire_jobs(_NOW) == [job_id]
    assert jobs.get_job(job_id) is None
    assert not (folder / "uploads" / "a.csv").exists()
    assert "no token" in caplog.text
    conn = db.get_connection()
    try:
        count = conn.execute("SELECT COUNT(*) FROM tombstones").fetchone()[0]
    finally:
        conn.close()
    assert count == 0


def test_a_live_job_keeps_a_valid_upload_beside_an_escaping_path(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import expire_jobs

    folder = _session(data, _SESSION_A)
    (folder / "uploads" / "a.csv").write_text("a\n", encoding="utf-8")
    expired = jobs.create_job(
        _SESSION_A,
        "matrix2map",
        {"csv_path": "uploads/a.csv"},
        expires_at=_PAST,
    )
    jobs.create_job(
        _SESSION_A,
        "matrix_average",
        {
            "csv_paths": ["../../outside.csv", "uploads/a.csv"],
            "topology_path": "../../ignored.csv",
        },
        expires_at=_FUTURE,
    )
    assert expire_jobs(_NOW) == [expired]
    assert (folder / "uploads" / "a.csv").is_file()


def test_a_parent_segment_inside_the_session_still_protects_the_file(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import expire_jobs

    folder = _session(data, _SESSION_A)
    (folder / "uploads" / "a.csv").write_text("a\n", encoding="utf-8")
    expired = jobs.create_job(
        _SESSION_A,
        "matrix2map",
        {"csv_path": "uploads/a.csv"},
        expires_at=_PAST,
    )
    jobs.create_job(
        _SESSION_A,
        "matrix2map",
        {"csv_path": "uploads/x/../a.csv"},
        expires_at=_FUTURE,
    )
    assert expire_jobs(_NOW) == [expired]
    assert (folder / "uploads" / "a.csv").is_file()


def test_an_expired_job_with_an_escaping_path_is_still_deleted(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import db, jobs
    from app.retention import expire_jobs

    folder = _session(data, _SESSION_A)
    job_id = jobs.create_job(
        _SESSION_A,
        "matrix2map",
        {"csv_path": "../../outside.csv"},
        expires_at=_PAST,
    )
    result = folder / "results" / job_id
    result.mkdir()
    (result / "matrix.csv").write_text("m\n", encoding="utf-8")
    token = jobs.get_job(job_id)["token"]
    assert jobs.get_job(job_id) is not None
    assert expire_jobs(_NOW, dry_run=True) == [job_id]
    assert expire_jobs(_NOW) == [job_id]
    assert jobs.get_job(job_id) is None
    assert not result.exists()
    conn = db.get_connection()
    try:
        row = conn.execute("SELECT token_hash FROM tombstones").fetchone()
    finally:
        conn.close()
    assert row["token_hash"] == jobs.token_hash(token)


def test_a_nul_in_one_path_does_not_drop_the_other(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import expire_jobs

    folder = _session(data, _SESSION_A)
    (folder / "uploads" / "a.csv").write_text("a\n", encoding="utf-8")
    expired = jobs.create_job(
        _SESSION_A,
        "matrix2map",
        {"csv_path": "uploads/a.csv"},
        expires_at=_PAST,
    )
    jobs.create_job(
        _SESSION_A,
        "matrix_average",
        {"csv_paths": ["uploads/a.csv\x00extra", "uploads/a.csv"]},
        expires_at=_FUTURE,
    )
    assert expire_jobs(_NOW) == [expired]
    assert (folder / "uploads" / "a.csv").is_file()


def test_an_odd_result_path_is_left_alone(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import expire_jobs

    folder = _session(data, _SESSION_A)
    odd = folder / "results" / "not-a-job"
    odd.mkdir()
    (odd / "file").write_text("keep\n", encoding="utf-8")
    job_id = jobs.create_job(
        _SESSION_A,
        "matrix2map",
        {"csv_path": "results/not-a-job/file"},
        expires_at=_PAST,
    )
    assert expire_jobs(_NOW) == [job_id]
    assert jobs.get_job(job_id) is None
    assert (odd / "file").is_file()


def _stamp(path: Path, when: datetime) -> None:
    """Set this path's own time. A symlink is not followed, so its target stays put."""
    stamp = when.timestamp()
    if path.is_symlink():
        os.utime(path, (stamp, stamp), follow_symlinks=False)
    else:
        os.utime(path, (stamp, stamp))


def test_an_old_unreferenced_upload_is_deleted(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import run_cleanup

    folder = _session(data, _SESSION_A)
    jobs.create_job(
        _SESSION_A, "matrix2map", {"csv_path": "uploads/kept.csv"}, expires_at=_FUTURE
    )
    (folder / "uploads" / "kept.csv").write_text("k\n", encoding="utf-8")
    old = folder / "uploads" / "old.csv"
    old.write_text("o\n", encoding="utf-8")
    _stamp(old, _NOW - timedelta(hours=48))
    assert run_cleanup(_NOW) == []
    assert not old.exists()
    assert (folder / "uploads" / "kept.csv").is_file()


def test_a_young_unreferenced_upload_is_kept(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import run_cleanup

    folder = _session(data, _SESSION_A)
    jobs.create_job(_SESSION_A, "matrix2map", {}, expires_at=_FUTURE)
    young = folder / "uploads" / "new.csv"
    young.write_text("n\n", encoding="utf-8")
    _stamp(young, _NOW)
    assert run_cleanup(_NOW) == []
    assert young.is_file()


def test_a_referenced_upload_is_kept(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import run_cleanup

    folder = _session(data, _SESSION_A)
    used = folder / "uploads" / "a.csv"
    used.write_text("a\n", encoding="utf-8")
    _stamp(used, _NOW - timedelta(hours=48))
    jobs.create_job(
        _SESSION_A, "matrix2map", {"csv_path": "uploads/a.csv"}, expires_at=_FUTURE
    )
    assert run_cleanup(_NOW) == []
    assert used.is_file()


def test_a_session_with_only_old_files_is_removed(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app.retention import run_cleanup

    session_id = "ef" * 16
    folder = data / "sessions" / session_id
    (folder / "empty").mkdir(parents=True)
    log = folder / "session.json"
    log.write_text("{}\n", encoding="utf-8")
    pdb = folder / "traj2pdb_output.pdb"
    pdb.write_text("pdb\n", encoding="utf-8")
    old = _NOW - timedelta(hours=48)
    _stamp(log, old)
    _stamp(pdb, old)
    assert run_cleanup(_NOW) == []
    assert not folder.exists()


def test_a_session_with_a_fresh_upload_and_no_job_is_kept(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app.retention import run_cleanup

    folder = _session(data, "12" * 16)
    fresh = folder / "uploads" / "fresh.csv"
    fresh.write_text("f\n", encoding="utf-8")
    _stamp(fresh, _NOW)
    assert run_cleanup(_NOW) == []
    assert folder.is_dir()
    assert fresh.is_file()


def _drop_job_keep_tombstone(job_id: str, deleted_at: str) -> str:
    from app import db, jobs

    token = jobs.get_job(job_id)["token"]
    jobs.add_tombstone(token, _PAST)
    conn = db.get_connection()
    try:
        conn.execute(
            "UPDATE tombstones SET deleted_at = ? WHERE token_hash = ?",
            (deleted_at, jobs.token_hash(token)),
        )
        conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        conn.commit()
    finally:
        conn.close()
    return token


def test_a_young_tombstone_still_answers_expired(monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path)
    from app import create_app, jobs
    from app.retention import run_cleanup

    job_id = jobs.create_job(_SESSION_A, "matrix2map", {}, expires_at=_FUTURE)
    deleted_at = (_NOW - timedelta(days=1)).isoformat()
    token = _drop_job_keep_tombstone(job_id, deleted_at)
    assert run_cleanup(_NOW) == []
    app = create_app()
    api = app.test_client().get("/api/jobs/" + token)
    assert api.status_code == 200
    assert api.get_json() == {"status": "expired", "outputs": []}
    page = app.test_client().get("/result/" + token)
    assert page.status_code == 200
    assert "Session expired" in page.get_data(as_text=True)


def test_an_old_tombstone_is_purged_and_the_token_is_a_404(monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path)
    from app import create_app, jobs
    from app.retention import run_cleanup

    job_id = jobs.create_job(_SESSION_A, "matrix2map", {}, expires_at=_FUTURE)
    token = _drop_job_keep_tombstone(job_id, "1999-01-01T00:00:00+00:00")
    app = create_app()
    client = app.test_client()
    unknown_api = client.get("/api/jobs/" + ("A" * 43))
    unknown_page = client.get("/result/" + ("B" * 43))
    assert run_cleanup(_NOW) == []
    assert jobs.is_tombstoned(token) is False
    api = client.get("/api/jobs/" + token)
    assert api.status_code == 404
    assert api.get_json() == unknown_api.get_json()
    assert api.headers.getlist("Set-Cookie") == []
    for name in ("X-Robots-Tag", "Referrer-Policy", "Cache-Control"):
        assert api.headers[name] == unknown_api.headers[name]
    page = client.get("/result/" + token)
    assert page.status_code == 404
    assert page.get_data() == unknown_page.get_data()
    assert page.headers.getlist("Set-Cookie") == []


def test_a_failed_step_does_not_stop_the_next(monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path)
    from app import jobs
    from app import retention

    job_id = jobs.create_job(_SESSION_A, "matrix2map", {}, expires_at=_FUTURE)
    token = _drop_job_keep_tombstone(job_id, "1999-01-01T00:00:00+00:00")

    def explode(*_args, **_kwargs):
        raise RuntimeError("sweep exploded")

    monkeypatch.setattr(retention, "sweep_orphan_uploads", explode)
    assert retention.run_cleanup(_NOW) == []
    assert jobs.is_tombstoned(token) is False


def test_a_second_cleanup_changes_nothing(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app.retention import run_cleanup

    folder = _session(data, _SESSION_A)
    old = folder / "uploads" / "old.csv"
    old.write_text("o\n", encoding="utf-8")
    _stamp(old, _NOW - timedelta(hours=48))
    assert run_cleanup(_NOW) == []
    assert not old.exists()
    assert run_cleanup(_NOW) == []
    assert not old.exists()


def test_dry_run_reports_every_step_and_deletes_nothing(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import run_cleanup

    folder = _session(data, _SESSION_A)
    job_id = jobs.create_job(
        _SESSION_A, "matrix2map", {"csv_path": "uploads/a.csv"}, expires_at=_PAST
    )
    upload = folder / "uploads" / "a.csv"
    upload.write_text("a\n", encoding="utf-8")
    extra = folder / "uploads" / "old.csv"
    extra.write_text("o\n", encoding="utf-8")
    _stamp(extra, _NOW - timedelta(hours=48))
    abandoned_id = "ef" * 16
    abandoned = data / "sessions" / abandoned_id / "uploads"
    abandoned.mkdir(parents=True)
    leftover = abandoned / "abandoned.csv"
    leftover.write_text("x\n", encoding="utf-8")
    _stamp(leftover, _NOW - timedelta(hours=48))
    other = jobs.create_job("cd" * 16, "matrix2map", {}, expires_at=_FUTURE)
    token = _drop_job_keep_tombstone(other, "1999-01-01T00:00:00+00:00")

    report = run_cleanup(_NOW, dry_run=True)
    assert report["jobs"] == [job_id]
    assert "uploads/a.csv" in report["uploads"]
    assert "uploads/old.csv" in report["uploads"]
    assert "uploads/abandoned.csv" in report["uploads"]
    assert abandoned_id in report["sessions"]
    assert jobs.token_hash(token) in report["tombstones"]
    assert upload.is_file()
    assert extra.is_file()
    assert leftover.is_file()
    assert abandoned.parent.is_dir()
    assert jobs.get_job(job_id) is not None
    assert jobs.is_tombstoned(token) is True


def _symlink(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("this account cannot create a symlink")


def test_an_old_symlink_named_by_a_live_job_is_kept(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import run_cleanup

    folder = _session(data, _SESSION_A)
    real = folder / "uploads" / "real.csv"
    real.write_text("r\n", encoding="utf-8")
    named = folder / "uploads" / "link.csv"
    _symlink(named, real)
    _stamp(named, _NOW - timedelta(hours=48))
    jobs.create_job(
        _SESSION_A, "matrix2map", {"csv_path": "uploads/link.csv"}, expires_at=_FUTURE
    )

    target = folder / "uploads" / "named.csv"
    target.write_text("n\n", encoding="utf-8")
    alias = folder / "uploads" / "alias.csv"
    _symlink(alias, target)
    _stamp(alias, _NOW - timedelta(hours=48))
    jobs.create_job(
        _SESSION_A, "matrix2map", {"csv_path": "uploads/named.csv"}, expires_at=_FUTURE
    )

    orphan_target = folder / "uploads" / "kept-target.csv"
    orphan_target.write_text("t\n", encoding="utf-8")
    _stamp(orphan_target, _NOW)
    orphan_link = folder / "uploads" / "orphan-link.csv"
    _symlink(orphan_link, orphan_target)
    _stamp(orphan_link, _NOW - timedelta(hours=48))

    assert run_cleanup(_NOW) == []
    assert named.is_symlink()
    assert real.is_file()
    assert alias.is_symlink()
    assert target.is_file()
    assert not orphan_link.exists()
    assert orphan_target.is_file()


def test_a_symlink_loop_does_not_stop_later_upload_cleanup(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import run_cleanup

    first_id = "00" * 16
    later_id = "ff" * 16
    first = _session(data, first_id)
    loop = first / "uploads" / "loop.csv"
    _symlink(loop, Path("loop.csv"))
    _stamp(loop, _NOW - timedelta(hours=48))
    live = first / "uploads" / "live.csv"
    live.write_text("l\n", encoding="utf-8")
    jobs.create_job(
        first_id, "matrix2map", {"csv_path": "uploads/live.csv"}, expires_at=_FUTURE
    )

    later = _session(data, later_id)
    old = later / "uploads" / "old.csv"
    old.write_text("o\n", encoding="utf-8")
    _stamp(old, _NOW - timedelta(hours=48))
    kept = later / "uploads" / "kept.csv"
    kept.write_text("k\n", encoding="utf-8")
    jobs.create_job(
        later_id, "matrix2map", {"csv_path": "uploads/kept.csv"}, expires_at=_FUTURE
    )

    report = run_cleanup(_NOW, dry_run=True)
    assert "uploads/loop.csv" in report["uploads"]
    assert "uploads/old.csv" in report["uploads"]
    assert loop.is_symlink()
    assert old.is_file()
    assert run_cleanup(_NOW) == []
    assert not loop.exists()
    assert live.is_file()
    assert not old.exists()
    assert kept.is_file()


def test_dry_run_lists_a_session_only_expired_jobs_would_empty(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import db, jobs
    from app.retention import run_cleanup

    expired_session = "ab" * 16
    folder = _session(data, expired_session)
    expired_id = jobs.create_job(
        expired_session, "matrix2map", {"csv_path": "uploads/a.csv"}, expires_at=_PAST
    )
    (folder / "uploads" / "a.csv").write_text("a\n", encoding="utf-8")
    log = folder / "session.json"
    log.write_text("{}\n", encoding="utf-8")
    _stamp(log, _NOW - timedelta(hours=48))

    running_session = "cd" * 16
    running_folder = _session(data, running_session)
    (running_folder / "uploads" / "a.csv").write_text("a\n", encoding="utf-8")
    running_id = jobs.create_job(
        running_session, "matrix2map", {"csv_path": "uploads/a.csv"}, expires_at=_FUTURE
    )
    assert jobs.claim_next_job(now=_NOW)["id"] == running_id
    conn = db.get_connection()
    try:
        conn.execute(
            "UPDATE jobs SET expires_at = ? WHERE id = ?",
            (_PAST, running_id),
        )
        conn.commit()
    finally:
        conn.close()

    young_session = "12" * 16
    young_folder = _session(data, young_session)
    jobs.create_job(
        young_session, "matrix2map", {"csv_path": "uploads/old.csv"}, expires_at=_PAST
    )
    (young_folder / "uploads" / "old.csv").write_text("o\n", encoding="utf-8")
    fresh = young_folder / "uploads" / "fresh.csv"
    fresh.write_text("f\n", encoding="utf-8")
    _stamp(fresh, _NOW)

    report = run_cleanup(_NOW, dry_run=True)
    assert expired_session in report["sessions"]
    assert running_session not in report["sessions"]
    assert young_session not in report["sessions"]
    assert folder.is_dir()
    assert jobs.get_job(expired_id) is not None
    assert jobs.get_job(running_id)["status"] == "running"

    deleted = run_cleanup(_NOW)
    assert expired_id in deleted
    assert running_id not in deleted
    assert not folder.exists()
    assert running_folder.is_dir()
    assert fresh.is_file()
    assert young_folder.is_dir()


def test_dry_run_keeps_a_parent_session_while_a_child_render_is_running(
    monkeypatch, tmp_path
):
    data = _ready(monkeypatch, tmp_path)
    from app import db, jobs
    from app.renders import claim_next_render, request_render
    from app.retention import run_cleanup

    parent_folder = _session(data, _SESSION_A)
    parent = jobs.create_job(_SESSION_A, "preprocess", {}, expires_at=_PAST)
    matrix = parent_folder / "results" / parent
    matrix.mkdir()
    (matrix / "matrix.csv").write_text("m\n", encoding="utf-8")
    jobs.mark_finished(parent, ["matrix.csv"], {})
    child_folder = _session(data, _SESSION_B)
    child = jobs.create_job(
        _SESSION_B,
        "shift",
        {"csv_from_job": parent},
        parent_job_id=parent,
        expires_at=_FUTURE,
    )
    jobs.mark_finished(child, ["shift.csv", "graph.png"], {})
    request_render(child, {"title": "Child"})
    assert claim_next_render()["job_id"] == child
    conn = db.get_connection()
    try:
        conn.execute("UPDATE jobs SET expires_at = ? WHERE id = ?", (_PAST, child))
        conn.commit()
    finally:
        conn.close()
    _age(parent_folder, datetime(2000, 1, 1, tzinfo=timezone.utc))
    _age(child_folder, datetime(2000, 1, 1, tzinfo=timezone.utc))

    report = run_cleanup(_NOW, dry_run=True)
    assert _SESSION_A not in report["sessions"]
    assert _SESSION_B not in report["sessions"]
    assert run_cleanup(_NOW) == []
    assert (matrix / "matrix.csv").is_file()
    assert jobs.get_job(parent) is not None
    assert jobs.get_job(child) is not None


def test_dry_run_omits_an_upload_a_live_job_still_uses(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import run_cleanup

    folder = _session(data, _SESSION_A)
    shared = folder / "uploads" / "a.csv"
    shared.write_text("a\n", encoding="utf-8")
    _stamp(shared, _NOW - timedelta(hours=48))
    expired_id = jobs.create_job(
        _SESSION_A, "matrix2map", {"csv_path": "uploads/a.csv"}, expires_at=_PAST
    )
    jobs.create_job(
        _SESSION_A, "matrix2map", {"csv_path": "uploads/a.csv"}, expires_at=_FUTURE
    )
    report = run_cleanup(_NOW, dry_run=True)
    assert expired_id in report["jobs"]
    assert "uploads/a.csv" not in report["uploads"]
    assert shared.is_file()
    assert run_cleanup(_NOW) == [expired_id]
    assert shared.is_file()


def test_dry_run_lists_an_upload_a_folded_symlink_does_not_use(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import run_cleanup

    folder = _session(data, _SESSION_A)
    elsewhere = folder / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "a.csv").write_text("else\n", encoding="utf-8")
    real = folder / "uploads" / "a.csv"
    real.write_text("a\n", encoding="utf-8")
    _stamp(real, _NOW - timedelta(hours=48))
    _symlink(folder / "uploads" / "sub", elsewhere)
    expired_id = jobs.create_job(
        _SESSION_A, "matrix2map", {"csv_path": "uploads/a.csv"}, expires_at=_PAST
    )
    jobs.create_job(
        _SESSION_A,
        "matrix2map",
        {"csv_path": "uploads/sub/../a.csv"},
        expires_at=_FUTURE,
    )
    report = run_cleanup(_NOW, dry_run=True)
    assert expired_id in report["jobs"]
    assert "uploads/a.csv" in report["uploads"]
    assert real.is_file()
    assert run_cleanup(_NOW) == [expired_id]
    assert not real.is_file()


def test_a_live_upload_keeps_its_sidecar(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import sweep_orphan_uploads

    folder = _session(data, _SESSION_A)
    used = folder / "uploads" / "a.csv"
    sidecar = folder / "uploads" / "a.csv.meta.json"
    used.write_text("a\n", encoding="utf-8")
    sidecar.write_text("{}\n", encoding="utf-8")
    _stamp(used, _NOW - timedelta(hours=48))
    _stamp(sidecar, _NOW - timedelta(hours=48))
    jobs.create_job(
        _SESSION_A, "matrix2map", {"csv_path": "uploads/a.csv"}, expires_at=_FUTURE
    )
    assert sweep_orphan_uploads(_NOW) == []
    assert used.is_file()
    assert sidecar.is_file()


def test_an_expired_job_deletes_the_sidecar_with_the_upload(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import run_cleanup

    folder = _session(data, _SESSION_A)
    used = folder / "uploads" / "a.csv"
    sidecar = folder / "uploads" / "a.csv.meta.json"
    used.write_text("a\n", encoding="utf-8")
    sidecar.write_text("{}\n", encoding="utf-8")
    job_id = jobs.create_job(
        _SESSION_A, "matrix2map", {"csv_path": "uploads/a.csv"}, expires_at=_PAST
    )
    assert run_cleanup(_NOW) == [job_id]
    assert not used.exists()
    assert not sidecar.exists()


def test_a_job_stored_during_expire_keeps_the_matrix_it_reuses(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app import retention

    folder = _session(data, _SESSION_A)
    owner = jobs.create_job(_SESSION_A, "preprocess", {}, expires_at=_PAST)
    matrix = folder / "results" / owner
    matrix.mkdir()
    (matrix / "matrix.csv").write_text("m\n", encoding="utf-8")
    created = {}
    real = retention._protection_sets

    def store_then_read(now=None):
        if "id" not in created:
            created["id"] = jobs.create_job(
                _SESSION_A,
                "matrix2map",
                {"csv_path": f"results/{owner}/matrix.csv"},
                expires_at=_FUTURE,
            )
        return real(now)

    monkeypatch.setattr(retention, "_protection_sets", store_then_read)
    assert retention.expire_jobs(_NOW) == [owner]
    assert (matrix / "matrix.csv").is_file()
    assert jobs.get_job(created["id"]) is not None
    assert jobs.get_job(owner) is None


def test_an_expired_preprocess_job_is_not_a_usable_parent(monkeypatch, tmp_path):
    _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.routes.api import _usable_parent

    parent = jobs.create_job(
        _SESSION_A, "preprocess", {}, expires_at=_PAST
    )
    jobs.mark_finished(parent, ["matrix.csv"], {})
    assert jobs.effective_status(jobs.get_job(parent)) == "expired"
    assert _usable_parent(jobs.get_job(parent)) is False


def _expired_parent_with_child(data, child_status):
    from app import jobs

    parent_folder = _session(data, _SESSION_A)
    parent = jobs.create_job(_SESSION_A, "preprocess", {}, expires_at=_PAST)
    matrix = parent_folder / "results" / parent
    matrix.mkdir()
    (matrix / "matrix.csv").write_text("m\n", encoding="utf-8")
    jobs.mark_finished(parent, ["matrix.csv"], {})
    child = jobs.create_job(
        _SESSION_A,
        "shift",
        {"csv_from_job": parent},
        parent_job_id=parent,
        expires_at=_FUTURE,
    )
    if child_status == "running":
        jobs.claim_next_job()
    elif child_status == "finished":
        jobs.mark_finished(child, ["shift.csv", "graph.png"], {})
    _age(parent_folder, datetime(2000, 1, 1, tzinfo=timezone.utc))
    return parent, matrix


def test_dry_run_keeps_a_parent_session_while_a_child_is_queued(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import run_cleanup

    parent, matrix = _expired_parent_with_child(data, "queued")
    report = run_cleanup(_NOW, dry_run=True)
    assert _SESSION_A not in report["sessions"]
    assert parent not in report["jobs"]
    assert run_cleanup(_NOW) == []
    assert jobs.get_job(parent) is not None
    assert (matrix / "matrix.csv").is_file()


def test_dry_run_keeps_a_parent_session_while_a_child_is_running(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import run_cleanup

    parent, matrix = _expired_parent_with_child(data, "running")
    report = run_cleanup(_NOW, dry_run=True)
    assert _SESSION_A not in report["sessions"]
    assert parent not in report["jobs"]
    assert run_cleanup(_NOW) == []
    assert jobs.get_job(parent) is not None
    assert (matrix / "matrix.csv").is_file()


def test_dry_run_keeps_a_parent_session_while_a_child_is_finished(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app import jobs
    from app.retention import run_cleanup

    parent, matrix = _expired_parent_with_child(data, "finished")
    report = run_cleanup(_NOW, dry_run=True)
    assert _SESSION_A not in report["sessions"]
    assert parent not in report["jobs"]
    assert run_cleanup(_NOW) == []
    assert jobs.get_job(parent) is not None
    assert (matrix / "matrix.csv").is_file()


def test_a_young_symlink_stays_and_its_target_is_not_deleted(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app.retention import run_cleanup

    folder = _session(data, _SESSION_A)
    target = folder / "uploads" / "young-target.csv"
    target.write_text("t\n", encoding="utf-8")
    link = folder / "uploads" / "young-link.csv"
    _symlink(link, target)
    _stamp(link, _NOW)
    _stamp(target, _NOW)
    assert run_cleanup(_NOW) == []
    assert link.is_symlink()
    assert target.is_file()


def test_a_sidecar_without_its_upload_is_swept(monkeypatch, tmp_path):
    data = _ready(monkeypatch, tmp_path)
    from app.retention import sweep_orphan_uploads

    folder = _session(data, _SESSION_A)
    sidecar = folder / "uploads" / "a.csv.meta.json"
    sidecar.write_text("{}\n", encoding="utf-8")
    _stamp(sidecar, _NOW - timedelta(hours=48))
    assert sweep_orphan_uploads(_NOW) == ["uploads/a.csv.meta.json"]
    assert not sidecar.exists()
