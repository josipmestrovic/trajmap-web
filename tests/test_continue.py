"""A map or a shift can read the matrix of a finished preprocess job.

The child may sit in another session. csv_from_job is that job's id.
A path sent beside it is not used.
"""

from pathlib import Path

import pytest

from app.core.errors import TrajMapError

PARENT_SESSION = "ab" * 16
CHILD_SESSION = "cd" * 16
MATRIX = "a,b,c,d\n1,2,3,4\n5,6,7,8\n9,10,11,12\n"
SOURCE = "The source matrix is not available."


def _ready():
    from app import db

    db.init_db()


def _parent_matrix(session_id=PARENT_SESSION, *, function="preprocess", outputs=None, status="finished"):
    """A preprocess row and its matrix.csv. status other than finished skips mark_finished."""
    from app import config, jobs

    _ready()
    job_id = jobs.create_job(
        session_id,
        function,
        {"trajectory_path": "uploads/" + ("ef" * 16) + "_run.dcd"},
    )
    folder = config.SESSIONS_DIR / session_id / "results" / job_id
    folder.mkdir(parents=True)
    (folder / "matrix.csv").write_text(MATRIX, encoding="utf-8")
    if status == "finished":
        jobs.mark_finished(job_id, outputs if outputs is not None else ["matrix.csv"], {})
    return job_id


def _shift_params(parent_id):
    return {
        "csv_from_job": parent_id,
        "res1": 1,
        "res2": 1,
        "time1": 2,
        "time2": 3,
        "title": "Shift",
        "label": "region",
    }


def test_a_map_reads_the_parent_matrix_from_another_session(monkeypatch):
    from app.core import dispatcher

    parent_id = _parent_matrix()
    seen = []

    def fake_render_map(matrix, out_png, title, **kwargs):
        seen.append(matrix.iloc[0, 0])
        Path(out_png).write_bytes(b"png")
        return {"n_residues": 3, "n_frames": 4}

    monkeypatch.setattr(dispatcher, "render_map", fake_render_map)
    result = dispatcher.run_job(
        "matrix2map",
        {"csv_from_job": parent_id, "csv_path": "uploads/not-the-matrix.csv", "title": "Map"},
        CHILD_SESSION,
        "job-map",
    )
    from app import config

    written = config.SESSIONS_DIR / CHILD_SESSION / "results" / "job-map" / "map.png"
    assert result["outputs"] == ["map.png"]
    assert written.is_file()
    assert seen == [1]


def test_a_shift_reads_the_parent_matrix_and_writes_both_files():
    from app import config
    from app.core import dispatcher

    parent_id = _parent_matrix()
    result = dispatcher.run_job(
        "shift",
        _shift_params(parent_id),
        CHILD_SESSION,
        "job-shift",
    )
    folder = config.SESSIONS_DIR / CHILD_SESSION / "results" / "job-shift"
    assert result["outputs"] == ["shift.csv", "graph.png"]
    assert (folder / "shift.csv").is_file()
    assert (folder / "graph.png").stat().st_size > 0


def test_a_parent_past_expiry_still_supplies_the_matrix():
    from app import db, jobs
    from app.core import dispatcher

    parent_id = _parent_matrix()
    conn = db.get_connection()
    try:
        conn.execute(
            "UPDATE jobs SET expires_at = ? WHERE id = ?",
            ("1999-01-01T00:00:00+00:00", parent_id),
        )
        conn.commit()
    finally:
        conn.close()
    assert jobs.get_job(parent_id)["status"] == "finished"
    result = dispatcher.run_job("shift", _shift_params(parent_id), CHILD_SESSION, "job-late")
    assert result["outputs"] == ["shift.csv", "graph.png"]


@pytest.mark.parametrize(
    "setup",
    ["missing", "not-preprocess", "still-queued", "no-output-name", "file-gone"],
)
def test_a_bad_parent_does_not_fall_back_to_csv_path(setup):
    from app import config
    from app.core import dispatcher

    if setup == "missing":
        _ready()
        parent_id = "ab" * 16
    elif setup == "not-preprocess":
        parent_id = _parent_matrix(function="matrix2map")
    elif setup == "still-queued":
        parent_id = _parent_matrix(status="queued")
    elif setup == "no-output-name":
        parent_id = _parent_matrix(outputs=["other.csv"])
    else:
        parent_id = _parent_matrix()
        folder = config.SESSIONS_DIR / PARENT_SESSION / "results" / parent_id
        (folder / "matrix.csv").unlink()

    uploads = config.SESSIONS_DIR / CHILD_SESSION / "uploads"
    uploads.mkdir(parents=True)
    (uploads / "decoy.csv").write_text(MATRIX, encoding="utf-8")
    with pytest.raises(TrajMapError, match=SOURCE):
        dispatcher.run_job(
            "matrix2map",
            {"csv_from_job": parent_id, "csv_path": "uploads/decoy.csv"},
            CHILD_SESSION,
            "job-bad",
        )
    assert not (config.SESSIONS_DIR / CHILD_SESSION / "results" / "job-bad" / "map.png").exists()


def test_a_non_string_parent_id_is_not_a_path():
    from app.core import dispatcher

    _ready()
    with pytest.raises(TrajMapError, match=SOURCE):
        dispatcher.run_job(
            "shift",
            {"csv_from_job": 12, "csv_path": "uploads/decoy.csv", "res1": 1, "res2": 1, "time1": 2, "time2": 2},
            CHILD_SESSION,
            "job-type",
        )


def test_a_matrix_symlink_outside_the_parent_folder_is_rejected():
    from app import config
    from app.core import dispatcher

    parent_id = _parent_matrix()
    folder = config.SESSIONS_DIR / PARENT_SESSION / "results" / parent_id
    outside = config.DATA_DIR / "outside.csv"
    outside.write_text(MATRIX, encoding="utf-8")
    matrix = folder / "matrix.csv"
    matrix.unlink()
    try:
        matrix.symlink_to(outside)
    except OSError:
        pytest.skip("this account cannot create a symlink")
    with pytest.raises(TrajMapError, match=SOURCE):
        dispatcher.run_job(
            "matrix2map",
            {"csv_from_job": parent_id},
            CHILD_SESSION,
            "job-link",
        )
