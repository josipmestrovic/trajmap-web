"""The renders table: revisions, supersede, and the last good render."""

import json
import sqlite3
import threading

import pytest


def _job(function: str = "matrix2map") -> str:
    from app import db, jobs

    db.init_db()
    return jobs.create_job("session-one", function, {"csv_path": "uploads/a.csv"})


def _statuses(job_id: str) -> list[tuple[int, str]]:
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


def test_revisions_start_at_one_and_increase():
    from app.renders import request_render

    job_id = _job()
    assert request_render(job_id, {"vmax": 1}) == 1
    assert request_render(job_id, {"vmax": 2}) == 2


def test_a_new_request_supersedes_older_queued_renders():
    from app.renders import STATUS_QUEUED, STATUS_SUPERSEDED, request_render

    job_id = _job()
    request_render(job_id, {"vmax": 1})
    request_render(job_id, {"vmax": 2})
    assert _statuses(job_id) == [(1, STATUS_SUPERSEDED), (2, STATUS_QUEUED)]


def test_a_running_render_is_not_superseded():
    from app import config
    from app.renders import STATUS_QUEUED, STATUS_RUNNING, request_render

    job_id = _job()
    request_render(job_id, {"vmax": 1})
    conn = sqlite3.connect(config.DB_PATH)
    try:
        conn.execute(
            "UPDATE renders SET status = ? WHERE job_id = ? AND revision = 1",
            (STATUS_RUNNING, job_id),
        )
        conn.commit()
    finally:
        conn.close()
    assert request_render(job_id, {"vmax": 2}) == 2
    assert _statuses(job_id) == [(1, STATUS_RUNNING), (2, STATUS_QUEUED)]


def test_request_render_rejects_an_unknown_job():
    from app import db
    from app.renders import request_render

    db.init_db()
    for job_id in (None, "", 5, "missing-job"):
        with pytest.raises(ValueError, match="Job was not found."):
            request_render(job_id, {"vmax": 1})
    from app import config

    conn = sqlite3.connect(config.DB_PATH)
    try:
        count = conn.execute("SELECT COUNT(*) FROM renders").fetchone()[0]
    finally:
        conn.close()
    assert count == 0


def test_request_render_does_not_require_a_finished_map_or_shift():
    from app.renders import request_render

    job_id = _job("preprocess")
    assert request_render(job_id, {"stride": 1}) == 1


def test_concurrent_request_render_calls_produce_unique_revisions():
    from app.renders import request_render

    job_id = _job()
    found = []
    errors = []

    def run():
        try:
            found.append(request_render(job_id, {"vmax": 1}))
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert sorted(found) == [1, 2]
    assert [status for _rev, status in _statuses(job_id)] == ["superseded", "queued"]


def test_latest_render_is_the_highest_revision():
    from app.renders import request_render, latest_render

    job_id = _job()
    request_render(job_id, {"vmax": 1})
    request_render(job_id, {"vmax": 2})
    row = latest_render(job_id)
    assert row["revision"] == 2
    assert row["status"] == "queued"
    assert row["params"] == {"vmax": 2}
    assert row["job_id"] == job_id


def test_last_good_render_is_none_until_render_json_is_set():
    from app import config, jobs
    from app.renders import last_good_render

    job_id = _job()
    assert last_good_render(job_id) is None
    stored = {"revision": 1, "params": {"vmax": 3}, "outputs": ["map.png"]}
    conn = sqlite3.connect(config.DB_PATH)
    try:
        conn.execute(
            "UPDATE jobs SET render_json = ? WHERE id = ?",
            (json.dumps(stored), job_id),
        )
        conn.commit()
    finally:
        conn.close()
    assert last_good_render(job_id) == stored
    assert jobs.get_job(job_id)["render_json"] == json.dumps(stored)


def _second_job() -> str:
    from app import jobs

    return jobs.create_job("session-one", "shift", {"csv_path": "uploads/b.csv"})


def test_claim_next_render_takes_the_oldest_across_jobs():
    from app import config
    from app.renders import claim_next_render, request_render

    older = _job()
    newer = _second_job()
    request_render(newer, {"vmax": 9})
    request_render(older, {"vmax": 1})
    conn = sqlite3.connect(config.DB_PATH)
    try:
        conn.execute(
            "UPDATE renders SET created_at = ? WHERE job_id = ?",
            ("2020-01-01T00:00:00+00:00", older),
        )
        conn.execute(
            "UPDATE renders SET created_at = ? WHERE job_id = ?",
            ("2021-01-01T00:00:00+00:00", newer),
        )
        conn.commit()
    finally:
        conn.close()
    first = claim_next_render()
    second = claim_next_render()
    assert first["job_id"] == older
    assert first["status"] == "running"
    assert first["started_at"]
    assert first["params"] == {"vmax": 1}
    assert second["job_id"] == newer
    assert claim_next_render() is None


def test_claim_skips_a_render_whose_job_has_expired():
    from app import config, jobs
    from app.renders import STATUS_QUEUED, claim_next_render, request_render

    expired = _job()
    live = _second_job()
    request_render(expired, {"vmax": 1})
    request_render(live, {"vmax": 2})
    conn = sqlite3.connect(config.DB_PATH)
    try:
        conn.execute(
            "UPDATE jobs SET expires_at = ? WHERE id = ?",
            ("2000-01-01T00:00:00+00:00", expired),
        )
        conn.commit()
    finally:
        conn.close()
    claimed = claim_next_render()
    assert claimed["job_id"] == live
    assert jobs.get_job(expired)["status"] == "queued"
    assert _statuses(expired) == [(1, STATUS_QUEUED)]


def test_finishing_stores_render_json_and_the_previous_revision():
    from app.renders import claim_next_render, last_good_render, mark_render_finished, request_render

    job_id = _job()
    request_render(job_id, {"vmax": 1})
    running = claim_next_render()
    done = mark_render_finished(running["id"], ["map.png"])
    assert done["applied"] is True
    assert done["status"] == "finished"
    assert done["revision"] == 1
    assert done["delete_own_folder"] is False
    assert done["previous_revision"] is None
    assert last_good_render(job_id) == {
        "revision": 1,
        "params": {"vmax": 1},
        "outputs": ["map.png"],
    }
    request_render(job_id, {"vmax": 4})
    second = claim_next_render()
    again = mark_render_finished(second["id"], ["map.png", "graph.png"])
    assert again["previous_revision"] == 1
    assert again["status"] == "finished"
    assert _statuses(job_id) == [(1, "finished"), (2, "finished")]
    assert last_good_render(job_id)["revision"] == 2
    assert last_good_render(job_id)["outputs"] == ["map.png", "graph.png"]


def test_finishing_with_a_newer_revision_does_not_change_render_json():
    from app import config
    from app.renders import (
        STATUS_RUNNING,
        claim_next_render,
        last_good_render,
        mark_render_finished,
        request_render,
    )

    job_id = _job()
    request_render(job_id, {"vmax": 1})
    running = claim_next_render()
    request_render(job_id, {"vmax": 2})
    assert _statuses(job_id)[0] == (1, STATUS_RUNNING)
    done = mark_render_finished(running["id"], ["map.png"])
    assert done["applied"] is True
    assert done["status"] == "superseded"
    assert done["delete_own_folder"] is True
    assert done["previous_revision"] is None
    assert last_good_render(job_id) is None
    conn = sqlite3.connect(config.DB_PATH)
    try:
        raw = conn.execute("SELECT render_json FROM jobs WHERE id = ?", (job_id,)).fetchone()[0]
    finally:
        conn.close()
    assert raw is None


def test_finishing_a_render_that_is_not_running_changes_nothing():
    from app.renders import mark_render_finished, request_render

    job_id = _job()
    request_render(job_id, {"vmax": 1})
    from app import config

    conn = sqlite3.connect(config.DB_PATH)
    try:
        render_id = conn.execute(
            "SELECT id FROM renders WHERE job_id = ?", (job_id,)
        ).fetchone()[0]
    finally:
        conn.close()
    assert mark_render_finished(render_id, ["map.png"])["status"] == "unchanged"
    assert mark_render_finished(999999, ["map.png"])["status"] == "unchanged"
    assert _statuses(job_id) == [(1, "queued")]


def test_an_older_finished_render_stays_finished():
    from app.renders import claim_next_render, mark_render_finished, request_render

    job_id = _job()
    request_render(job_id, {"vmax": 1})
    mark_render_finished(claim_next_render()["id"], ["map.png"])
    request_render(job_id, {"vmax": 2})
    assert _statuses(job_id)[0] == (1, "finished")


def test_a_failed_render_stores_the_message_only_while_running():
    from app import config
    from app.renders import claim_next_render, mark_render_failed, request_render

    job_id = _job()
    request_render(job_id, {"vmax": 1})
    conn = sqlite3.connect(config.DB_PATH)
    try:
        queued_id = conn.execute(
            "SELECT id FROM renders WHERE job_id = ?", (job_id,)
        ).fetchone()[0]
    finally:
        conn.close()
    assert mark_render_failed(queued_id, "too long") is False
    running = claim_next_render()
    assert mark_render_failed(running["id"], "too long") is True
    assert mark_render_failed(running["id"], "again") is False
    conn = sqlite3.connect(config.DB_PATH)
    try:
        row = conn.execute(
            "SELECT status, error_message FROM renders WHERE id = ?", (running["id"],)
        ).fetchone()
    finally:
        conn.close()
    assert row == ("failed", "too long")


def test_recover_running_renders_marks_them_failed_and_returns_them():
    from app import config
    from app.renders import (
        INTERRUPTED_MESSAGE,
        claim_next_render,
        recover_running_renders,
        request_render,
    )

    job_id = _job()
    request_render(job_id, {"vmax": 1})
    running = claim_next_render()
    found = recover_running_renders()
    assert found == [{
        "id": running["id"],
        "job_id": job_id,
        "revision": 1,
        "example_key": None,
        "preview_id": None,
    }]
    assert recover_running_renders() == []
    conn = sqlite3.connect(config.DB_PATH)
    try:
        row = conn.execute(
            "SELECT status, error_message FROM renders WHERE id = ?", (running["id"],)
        ).fetchone()
    finally:
        conn.close()
    assert row == ("failed", INTERRUPTED_MESSAGE)


def test_count_queued_skips_an_expired_job_and_a_row_with_no_job():
    from app import config
    from app.renders import count_queued, request_render

    expired = _job()
    live = _second_job()
    request_render(expired, {"vmax": 1})
    request_render(live, {"vmax": 2})
    conn = sqlite3.connect(config.DB_PATH)
    try:
        conn.execute(
            "UPDATE jobs SET expires_at = ? WHERE id = ?",
            ("2000-01-01T00:00:00+00:00", expired),
        )
        conn.execute(
            "INSERT INTO renders (job_id, revision, params_json, status, created_at) "
            "VALUES (NULL, 1, '{}', 'queued', '2026-01-02T03:04:05+00:00')"
        )
        conn.commit()
    finally:
        conn.close()
    assert count_queued() == 1


_PREVIEW = "ab" * 16
_OTHER = "cd" * 16


def test_preview_revisions_supersede_only_the_same_pair():
    from app.renders import (
        STATUS_QUEUED,
        STATUS_SUPERSEDED,
        latest_preview,
        request_preview,
    )
    from app import db

    db.init_db()
    assert request_preview("map", _PREVIEW, {"title": "One"}) == 1
    assert request_preview("map", _PREVIEW, {"title": "Two"}) == 2
    assert request_preview("shift", _PREVIEW, {"title": "Shift"}) == 1
    latest = latest_preview("map", _PREVIEW)
    assert latest["revision"] == 2
    assert latest["status"] == STATUS_QUEUED
    from app import config
    import sqlite3

    conn = sqlite3.connect(config.DB_PATH)
    try:
        rows = list(
            conn.execute(
                "SELECT example_key, revision, status FROM renders "
                "WHERE preview_id = ? ORDER BY example_key, revision",
                (_PREVIEW,),
            )
        )
    finally:
        conn.close()
    assert rows == [
        ("map", 1, STATUS_SUPERSEDED),
        ("map", 2, STATUS_QUEUED),
        ("shift", 1, STATUS_QUEUED),
    ]


def test_count_queued_includes_an_unexpired_preview_and_skips_an_expired_one():
    from app import config, db
    from app.renders import count_queued, request_preview
    import sqlite3

    db.init_db()
    request_preview("map", _PREVIEW, {"title": "Live"})
    request_preview("shift", _OTHER, {"title": "Old"})
    conn = sqlite3.connect(config.DB_PATH)
    try:
        conn.execute(
            "UPDATE renders SET created_at = ? WHERE preview_id = ?",
            ("2000-01-01T00:00:00+00:00", _OTHER),
        )
        conn.commit()
    finally:
        conn.close()
    assert count_queued() == 1


def test_claim_next_render_skips_an_expired_preview_and_keeps_fifo():
    from app import config, db
    from app.renders import claim_next_render, request_preview, request_render
    import sqlite3

    job_id = _job()
    request_preview("map", _OTHER, {"title": "Old"})
    conn = sqlite3.connect(config.DB_PATH)
    try:
        conn.execute(
            "UPDATE renders SET created_at = ? WHERE preview_id = ?",
            ("2000-01-01T00:00:00+00:00", _OTHER),
        )
        conn.commit()
    finally:
        conn.close()
    request_render(job_id, {"title": "Job"})
    request_preview("map", _PREVIEW, {"title": "Live"})
    first = claim_next_render()
    second = claim_next_render()
    third = claim_next_render()
    assert first["job_id"] == job_id
    assert second["preview_id"] == _PREVIEW
    assert third is None
    conn = sqlite3.connect(config.DB_PATH)
    try:
        status = conn.execute(
            "SELECT status FROM renders WHERE preview_id = ?", (_OTHER,)
        ).fetchone()[0]
    finally:
        conn.close()
    assert status == "queued"


def test_finishing_a_preview_does_not_write_a_job_render():
    from app import db
    from app.renders import (
        STATUS_FINISHED,
        claim_next_render,
        last_good_preview,
        mark_render_finished,
        request_preview,
    )

    db.init_db()
    request_preview("map", _PREVIEW, {"title": "One"})
    claimed = claim_next_render()
    result = mark_render_finished(claimed["id"], ["map.png"])
    assert result["status"] == STATUS_FINISHED
    assert result["previous_revision"] is None
    good = last_good_preview("map", _PREVIEW)
    assert good["revision"] == 1
    assert good["params"] == {"title": "One"}


def test_recover_returns_a_running_preview():
    from app import db
    from app.renders import claim_next_render, recover_running_renders, request_preview

    db.init_db()
    request_preview("average", _PREVIEW, {"title": "Avg"})
    running = claim_next_render()
    found = recover_running_renders()
    assert found == [{
        "id": running["id"],
        "job_id": None,
        "revision": 1,
        "example_key": "average",
        "preview_id": _PREVIEW,
    }]
