"""The worker claims the next queued job that has not expired.

Expiry is effective_status. A text compare would disagree when one timestamp
has fractional seconds and the other does not. now is passed in, so these
tests do not sleep and do not read the clock.
"""

import sys
from datetime import datetime, timezone
from pathlib import Path


def _worker_targets():
    tests_dir = str(Path(__file__).resolve().parent)
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)
    import worker_targets

    return worker_targets


def _stamp_created(job_id: str, created_at: str) -> None:
    from app import db

    conn = db.get_connection()
    try:
        conn.execute(
            "UPDATE jobs SET created_at = ? WHERE id = ?",
            (created_at, job_id),
        )
        conn.commit()
    finally:
        conn.close()


def test_an_expired_queued_job_is_skipped_and_stays_queued():
    from app import db, jobs
    from app.worker import recover_interrupted_jobs

    db.init_db()
    same_instant = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
    older = jobs.create_job(
        "ab" * 16,
        "matrix2map",
        {},
        expires_at="2026-12-14T10:00:00.000000+00:00",
    )
    younger = jobs.create_job(
        "ab" * 16,
        "matrix2map",
        {},
        expires_at="2026-12-21T10:00:00+00:00",
    )
    _stamp_created(older, "2026-01-01T00:00:00+00:00")
    _stamp_created(younger, "2026-01-02T00:00:00+00:00")

    recover_interrupted_jobs()
    assert jobs.get_job(older)["status"] == "queued"

    claimed = jobs.claim_next_job(now=same_instant)
    assert claimed["id"] == younger
    assert jobs.get_job(younger)["status"] == "running"
    assert jobs.get_job(older)["status"] == "queued"


def test_a_queued_job_with_no_expiry_is_claimed():
    from app import db, jobs

    db.init_db()
    job_id = jobs.create_job("cd" * 16, "matrix2map", {})
    conn = db.get_connection()
    try:
        conn.execute("UPDATE jobs SET expires_at = NULL WHERE id = ?", (job_id,))
        conn.commit()
    finally:
        conn.close()

    claimed = jobs.claim_next_job(now=datetime(2099, 1, 1, tzinfo=timezone.utc))
    assert claimed["id"] == job_id
    assert jobs.get_job(job_id)["status"] == "running"
    assert jobs.get_job(job_id)["expires_at"] is None


def test_a_running_job_past_expiry_is_stored_finished():
    from app import db, jobs
    from app.worker import execute_job

    db.init_db()
    job_id = jobs.create_job(
        "ef" * 16,
        "matrix2map",
        {},
        expires_at="2000-01-01T00:00:00+00:00",
    )
    claimed = jobs.claim_next_job(now=datetime(1999, 1, 1, tzinfo=timezone.utc))
    assert claimed["id"] == job_id
    assert jobs.get_job(job_id)["status"] == "running"

    execute_job(claimed, runner=_worker_targets().finish_ok, timeout_seconds=30)

    stored = jobs.get_job(job_id)
    assert stored["status"] == "finished"
    assert jobs.effective_status(
        stored, now=datetime(2000, 1, 1, tzinfo=timezone.utc)
    ) == "expired"
