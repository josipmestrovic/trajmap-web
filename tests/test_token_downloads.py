"""Token downloads. No worker and no spawned process."""

from app import db


def _ready():
    db.init_db()


def _session():
    return "ab" * 16


def _place(session_id, job_id, name, payload=b"png"):
    from app import config

    folder = config.SESSIONS_DIR / session_id / "results" / job_id
    folder.mkdir(parents=True)
    (folder / name).write_bytes(payload)
    return folder


def test_output_file_returns_a_finished_jobs_real_file():
    from app import jobs
    from app.result_view import output_file

    _ready()
    session_id = _session()
    job_id = jobs.create_job(session_id, "matrix2map", {})
    jobs.mark_finished(job_id, ["map.png"], {})
    folder = _place(session_id, job_id, "map.png")
    found = output_file(jobs.get_job(job_id)["token"], "map.png")
    assert found == (folder.resolve(), "map.png")


def test_output_file_rejects_an_unsafe_or_unlisted_name():
    from app import config, jobs
    from app.result_view import output_file

    _ready()
    session_id = _session()
    job_id = jobs.create_job(session_id, "matrix2map", {})
    jobs.mark_finished(job_id, ["map.png"], {})
    _place(session_id, job_id, "map.png")
    token = jobs.get_job(job_id)["token"]
    before = list(config.SESSIONS_DIR.rglob("*")) if config.SESSIONS_DIR.exists() else []
    for name in ("nope.png", "..", "../map.png", "a/b", "a\\b", "map.png ", ".", ""):
        assert output_file(token, name) is None
    assert output_file("abc", "map.png") is None
    after = list(config.SESSIONS_DIR.rglob("*"))
    assert after == before


def test_output_file_rejects_a_listed_name_that_is_not_on_disk():
    from app import config, jobs
    from app.result_view import output_file

    _ready()
    session_id = _session()
    job_id = jobs.create_job(session_id, "matrix2map", {})
    jobs.mark_finished(job_id, ["map.png"], {})
    (config.SESSIONS_DIR / session_id / "results" / job_id).mkdir(parents=True)
    assert output_file(jobs.get_job(job_id)["token"], "map.png") is None


def test_output_file_rejects_expired_tombstoned_and_unfinished_jobs():
    from app import jobs
    from app.result_view import output_file

    _ready()
    session_id = _session()

    def finished_with_file(**kwargs):
        job_id = jobs.create_job(session_id, "matrix2map", {}, **kwargs)
        jobs.mark_finished(job_id, ["map.png"], {})
        _place(session_id, job_id, "map.png")
        return job_id

    expired_id = finished_with_file(expires_at="2000-01-01T00:00:00+00:00")
    assert output_file(jobs.get_job(expired_id)["token"], "map.png") is None

    buried_id = finished_with_file()
    buried = jobs.get_job(buried_id)
    jobs.add_tombstone(buried["token"], buried["expires_at"])
    assert output_file(buried["token"], "map.png") is None

    for status in ("queued", "running", "failed", "timeout", "interrupted", "resource_limit"):
        job_id = finished_with_file()
        if status == "failed":
            jobs.mark_ended(job_id, status, "ended")
        elif status in ("timeout", "interrupted", "resource_limit"):
            jobs.mark_ended(job_id, status, "ended")
        else:
            conn = db.get_connection()
            try:
                conn.execute("UPDATE jobs SET status = ? WHERE id = ?", (status, job_id))
                conn.commit()
            finally:
                conn.close()
        assert output_file(jobs.get_job(job_id)["token"], "map.png") is None
