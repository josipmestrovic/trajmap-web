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


def test_shift_axis_follows_frames_and_stops_at_x_max(monkeypatch, tmp_path):
    from app.core.trajmap_core import shift2graph

    frames = list(range(50, 71))
    data = pd.DataFrame({"frame": frames, "shift": [1.0] * len(frames)})
    recorded = {}
    real_subplots = shift2graph.__globals__["plt"].subplots

    def spy(*args, **kwargs):
        fig, ax = real_subplots(*args, **kwargs)
        real_ticks = ax.set_xticks
        real_limit = ax.set_xlim

        def remember_ticks(values, *tick_args, **tick_kwargs):
            recorded.setdefault("ticks", []).append(list(values))
            return real_ticks(values, *tick_args, **tick_kwargs)

        def remember_limit(*limit_args, **limit_kwargs):
            recorded.setdefault("limits", []).append(limit_args)
            return real_limit(*limit_args, **limit_kwargs)

        ax.set_xticks = remember_ticks
        ax.set_xlim = remember_limit
        return fig, ax

    monkeypatch.setattr(shift2graph.__globals__["plt"], "subplots", spy)
    shift2graph(
        data,
        str(tmp_path / "graph.png"),
        "Shift",
        "region",
        x_min=50,
        x_max=70,
        x_step=20,
    )
    assert (50, 70) in recorded["limits"]
    ticks = recorded["ticks"][-1]
    assert ticks[0] == 50
    assert max(ticks) <= 70


def test_shift_graph_rejects_a_reversed_axis_and_draws_one_frame(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    session_id = "session-one"
    uploads = data / "sessions" / session_id / "uploads"
    uploads.mkdir(parents=True)
    pd.DataFrame({"frame": [50], "shift": [1.0]}).to_csv(uploads / "one.csv", index=False)
    pd.DataFrame({"frame": [50, 60], "shift": [1.0, 2.0]}).to_csv(
        uploads / "two.csv", index=False
    )

    with pytest.raises(TrajMapError, match="x_min must be less than x_max"):
        dispatcher.run_job(
            "shift2graph",
            {
                "shift_csv_path": "uploads/two.csv",
                "title": "Shift",
                "label": "region",
                "x_min": 12,
                "x_max": 10,
            },
            session_id,
            "job-reversed",
        )

    from app.core import trajmap_core

    captured = {}
    real_subplots = trajmap_core.plt.subplots

    def spy(*args, **kwargs):
        fig, ax = real_subplots(*args, **kwargs)
        captured["ax"] = ax
        return fig, ax

    monkeypatch.setattr(trajmap_core.plt, "subplots", spy)
    dispatcher.run_job(
        "shift2graph",
        {"shift_csv_path": "uploads/one.csv", "title": "Shift", "label": "region"},
        session_id,
        "job-one",
    )
    assert (data / "sessions" / session_id / "results" / "job-one" / "graph.png").is_file()
    line = captured["ax"].lines[0]
    assert len(captured["ax"].lines) == 1
    assert line.get_marker() == "o"
    assert line.get_linestyle() == "None"
    assert line.get_markersize() == 5
    assert line.get_color() == "black"
    assert list(line.get_xdata()) == [50.0]
    assert list(line.get_ydata()) == [1.0]
    assert list(captured["ax"].get_xticks()) == [50.0]
    assert captured["ax"].get_ylim() == (0.0, 5.0)


def test_numbers_accept_exact_integers_and_reject_the_rest():
    from app.core.dispatcher import _finite_number, _whole_number

    assert _whole_number("25.0", "x_major") == 25
    assert _whole_number(25.0, "x_major") == 25
    assert type(_whole_number("25", "x_major")) is int

    for bad in (25.5, True, "nan", "inf", float("nan"), float("inf")):
        with pytest.raises(TrajMapError, match="x_major must be a whole number"):
            _whole_number(bad, "x_major")

    for bad in ("nan", "inf", float("nan"), float("inf"), True):
        with pytest.raises(TrajMapError, match="vmin must be a finite number"):
            _finite_number(bad, "vmin")
