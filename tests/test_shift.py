from pathlib import Path

import pandas as pd
import pytest

from app.core.errors import TrajMapError

RANGE = r"frames 2-5 and residues 1-3 \(frame 1 is the empty reference\)"


def _point_data_at(monkeypatch, tmp_path):
    from app import config

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SESSIONS_DIR", data / "sessions")
    monkeypatch.setattr(config, "SAMPLE_DIR", data / "sample")
    monkeypatch.setattr(config, "DB_PATH", data / "trajmap.db")
    return data


def _matrix(data, session_id="session-one"):
    uploads = data / "sessions" / session_id / "uploads"
    uploads.mkdir(parents=True)
    # Three residues and four real frames: frames 2-5, residues 1-3.
    (uploads / "matrix.csv").write_text(
        "a,b,c,d\n1,2,3,4\n5,6,7,8\n9,10,11,12\n",
        encoding="utf-8",
    )
    return "uploads/matrix.csv"


def test_shift_converts_core_numbers_to_indexes(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    dispatcher.run_job(
        "matrix2shift",
        {
            "csv_path": _matrix(data),
            "res1": 1,
            "res2": 1,
            "time1": 2,
            "time2": 3,
        },
        "session-one",
        "job-start",
    )
    start = pd.read_csv(
        data / "sessions" / "session-one" / "results" / "job-start" / "shift.csv"
    )
    assert start["frame"].tolist() == [2, 3]
    assert start["shift"].tolist() == [1, 2]

    dispatcher.run_job(
        "matrix2shift",
        {
            "csv_path": "uploads/matrix.csv",
            "res1": 3,
            "res2": 3,
            "time1": 5,
            "time2": 5,
        },
        "session-one",
        "job-edge",
    )
    edge = pd.read_csv(
        data / "sessions" / "session-one" / "results" / "job-edge" / "shift.csv"
    )
    assert edge["frame"].tolist() == [5]
    assert edge["shift"].tolist() == [12]


@pytest.mark.parametrize(
    "params",
    [
        {"res1": 1, "res2": 1, "time1": 1, "time2": 2},
        {"res1": 0, "res2": 1, "time1": 2, "time2": 2},
        {"res1": 1, "res2": 4, "time1": 2, "time2": 2},
        {"res1": 1, "res2": 1, "time1": 2, "time2": 6},
    ],
)
def test_shift_rejects_numbers_outside_the_matrix(monkeypatch, tmp_path, params):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    with pytest.raises(TrajMapError, match=RANGE):
        dispatcher.run_job(
            "matrix2shift",
            {"csv_path": _matrix(data), **params},
            "session-one",
            "job-bad",
        )


def test_shift_graph_axis_ends_at_the_last_frame(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    session_id = "session-one"
    uploads = data / "sessions" / session_id / "uploads"
    uploads.mkdir(parents=True)
    frames = list(range(2, 41))
    pd.DataFrame({"frame": frames, "shift": [1.0] * len(frames)}).to_csv(
        uploads / "shift.csv", index=False
    )
    seen = []

    def fake_shift2graph(shift_data, output_path, title, label, **kwargs):
        seen.append(kwargs)
        Path(output_path).write_bytes(b"png")
        return {"output_path": output_path}

    monkeypatch.setattr(dispatcher.core, "shift2graph", fake_shift2graph)
    dispatcher.run_job(
        "shift2graph",
        {"shift_csv_path": "uploads/shift.csv", "title": "Shift", "label": "region"},
        session_id,
        "job-auto",
    )
    assert seen[0]["x_min"] == 2.0
    assert seen[0]["x_max"] == 40.0

    dispatcher.run_job(
        "shift2graph",
        {
            "shift_csv_path": "uploads/shift.csv",
            "title": "Shift",
            "label": "region",
            "x_max": 80,
        },
        session_id,
        "job-given",
    )
    assert seen[1]["x_max"] == 80.0
