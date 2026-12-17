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


@pytest.mark.parametrize("function", ["matrix2shift", "shift"])
@pytest.mark.parametrize(
    "params",
    [
        {"res1": 1, "res2": 1, "time1": 1, "time2": 2},
        {"res1": 0, "res2": 1, "time1": 2, "time2": 2},
        {"res1": 1, "res2": 4, "time1": 2, "time2": 2},
        {"res1": 1, "res2": 1, "time1": 2, "time2": 6},
    ],
)
def test_shift_rejects_numbers_outside_the_matrix(monkeypatch, tmp_path, function, params):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    with pytest.raises(TrajMapError, match=RANGE):
        dispatcher.run_job(
            function,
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
    assert captured["ax"].get_ylim() == (0.0, 2.0)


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


def _drawn_axis(monkeypatch):
    from app.core import trajmap_core

    captured = {}
    real_subplots = trajmap_core.plt.subplots

    def spy(*args, **kwargs):
        fig, ax = real_subplots(*args, **kwargs)
        captured["ax"] = ax
        return fig, ax

    monkeypatch.setattr(trajmap_core.plt, "subplots", spy)
    return captured


def test_sample_shift_axis_tops_out_at_seven(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher
    from app.core.sample_data import get_sample_csv_path

    session_id = "session-one"
    uploads = data / "sessions" / session_id / "uploads"
    uploads.mkdir(parents=True)
    sample = Path(get_sample_csv_path())
    (uploads / "sample_matrix.csv").write_bytes(sample.read_bytes())
    dispatcher.run_job(
        "matrix2shift",
        {
            "csv_path": "uploads/sample_matrix.csv",
            "res1": 11,
            "res2": 11,
            "time1": 2,
            "time2": 101,
        },
        session_id,
        "job-shift",
    )
    captured = _drawn_axis(monkeypatch)
    dispatcher.run_job(
        "shift2graph",
        {
            "shift_csv_path": "results/job-shift/shift.csv",
            "title": "Shift",
            "label": "region",
            "roll_avg": 10,
        },
        session_id,
        "job-graph",
    )
    ax = captured["ax"]
    assert ax.get_ylim()[1] == 7
    for line in ax.lines:
        finite = [value for value in line.get_ydata() if value == value]
        assert max(finite) <= 7


def test_explicit_y_max_is_kept_and_the_legend_names_the_average(monkeypatch, tmp_path):
    from app.core.trajmap_core import shift2graph

    frames = list(range(2, 22))
    series = pd.DataFrame({"frame": frames, "shift": [6.0] * len(frames)})
    captured = _drawn_axis(monkeypatch)
    shift2graph(series, str(tmp_path / "kept.png"), "Shift", "region", y_max=5)
    assert captured["ax"].get_ylim() == (0.0, 5.0)

    captured = _drawn_axis(monkeypatch)
    shift2graph(series, str(tmp_path / "auto.png"), "Shift", "region", roll_avg=10)
    assert captured["ax"].get_ylim()[1] == 7
    assert captured["ax"].lines[1].get_label() == "rolling average"


def test_single_frame_top_comes_from_the_raw_value(monkeypatch, tmp_path):
    from app.core.trajmap_core import shift2graph

    series = pd.DataFrame({"frame": [8], "shift": [3.2]})
    captured = _drawn_axis(monkeypatch)
    shift2graph(
        series,
        str(tmp_path / "one.png"),
        "Shift",
        "region",
        x_min=7.5,
        x_max=8.5,
    )
    assert len(captured["ax"].lines) == 1
    assert captured["ax"].get_ylim()[1] == 4


def test_nan_series_is_rejected_before_drawing(monkeypatch, tmp_path):
    from app.core.trajmap_core import shift2graph

    captured = _drawn_axis(monkeypatch)
    series = pd.DataFrame({"frame": [2], "shift": [float("nan")]})
    with pytest.raises(TrajMapError, match="No finite shift values to plot"):
        shift2graph(
            series,
            str(tmp_path / "empty.png"),
            "Shift",
            "region",
            x_min=1.5,
            x_max=2.5,
        )
    assert "ax" not in captured


def test_frame_tick_does_not_widen_the_x_axis(monkeypatch, tmp_path):
    from app.core.trajmap_core import shift2graph

    series = pd.DataFrame({"frame": [50], "shift": [1.0]})
    captured = _drawn_axis(monkeypatch)
    shift2graph(
        series,
        str(tmp_path / "narrow.png"),
        "Shift",
        "region",
        x_min=0,
        x_max=10,
    )
    assert captured["ax"].get_xlim() == (0.0, 10.0)
    assert 50 not in list(captured["ax"].get_xticks())


def test_y_max_of_zero_is_rejected(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    session_id = "session-one"
    uploads = data / "sessions" / session_id / "uploads"
    uploads.mkdir(parents=True)
    pd.DataFrame({"frame": [2, 3], "shift": [1.0, 2.0]}).to_csv(
        uploads / "shift.csv", index=False
    )
    with pytest.raises(TrajMapError, match="y_min must be less than y_max"):
        dispatcher.run_job(
            "shift2graph",
            {
                "shift_csv_path": "uploads/shift.csv",
                "title": "Shift",
                "label": "region",
                "y_max": 0,
            },
            session_id,
            "job-zero",
        )


def test_rolling_average_is_off_unless_a_window_is_set(monkeypatch, tmp_path):
    from app.core.trajmap_core import shift2graph

    series = pd.DataFrame({"frame": list(range(2, 12)), "shift": [1.0] * 10})
    for extra in ({}, {"roll_avg": 0}):
        captured = _drawn_axis(monkeypatch)
        shift2graph(series, str(tmp_path / "off.png"), "Shift", "region", **extra)
        labels = [line.get_label() for line in captured["ax"].lines]
        assert labels == ["region"]

    captured = _drawn_axis(monkeypatch)
    shift2graph(series, str(tmp_path / "on.png"), "Shift", "region", roll_avg=3)
    labels = [line.get_label() for line in captured["ax"].lines]
    assert labels == ["region", "rolling average"]


def test_dispatcher_defaults_the_rolling_average_to_off(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    uploads = data / "sessions" / "session-one" / "uploads"
    uploads.mkdir(parents=True)
    pd.DataFrame({"frame": [2, 3, 4], "shift": [1.0, 2.0, 3.0]}).to_csv(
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
        "session-one",
        "job-off",
    )
    assert seen[0]["roll_avg"] == 0


@pytest.mark.parametrize(
    "function,params,match",
    [
        ("validate_csv", {}, "csv_path is required."),
        ("matrix2map", {}, "csv_path is required."),
        ("matrix2shift", {}, "csv_path is required."),
        ("shift", {}, "csv_path is required."),
        ("shift2graph", {}, "shift_csv_path is required."),
        ("matrix_average", {}, "csv_paths is required."),
        ("matrix_subtract", {}, "csv_path_a is required."),
        ("matrix_subtract", {"csv_path_a": "uploads/a.csv"}, "csv_path_b is required."),
    ],
)
def test_missing_parameters_are_readable(monkeypatch, tmp_path, function, params, match):
    _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    with pytest.raises(TrajMapError, match=match):
        dispatcher.run_job(function, params, "session-one", "job-missing")


@pytest.mark.parametrize("relative", ["../secret.csv", "{outside}"])
def test_a_path_outside_the_session_is_readable(monkeypatch, tmp_path, relative):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    outside = tmp_path / "secret.csv"
    outside.write_text("a\n1\n", encoding="utf-8")
    path = str(outside) if relative == "{outside}" else relative
    with pytest.raises(TrajMapError, match="Path is outside the session directory."):
        dispatcher.run_job(
            "matrix2map",
            {"csv_path": path},
            "session-one",
            "job-outside",
        )
    assert data.is_dir()


@pytest.mark.parametrize("value", [123, None, ["uploads/a.csv"]])
def test_a_non_string_path_names_the_parameter(monkeypatch, tmp_path, value):
    _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    with pytest.raises(TrajMapError, match="^csv_path must be a file path.$"):
        dispatcher.run_job(
            "matrix2map",
            {"csv_path": value},
            "session-one",
            "job-path-type",
        )


def test_a_non_string_entry_in_a_path_list_names_the_parameter(monkeypatch, tmp_path):
    _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    with pytest.raises(TrajMapError, match="^csv_paths must be a file path.$"):
        dispatcher.run_job(
            "matrix_average",
            {"csv_paths": ["uploads/a.csv", None]},
            "session-one",
            "job-path-list",
        )


def test_one_shift_job_matches_the_csv_and_writes_the_graph(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    params = {
        "csv_path": _matrix(data),
        "res1": 1,
        "res2": 2,
        "time1": 2,
        "time2": 4,
        "title": "Shift graph",
        "label": "region",
        "roll_avg": 0,
        "color": "black",
    }
    drawn = []
    real_draw = dispatcher.core.shift2graph
    real_read = pd.read_csv

    def spy(shift_data, output_path, title, label, **kwargs):
        drawn.append(shift_data.copy())
        return real_draw(shift_data, output_path, title, label, **kwargs)

    def read_csv(path, *args, **kwargs):
        if str(path).replace("\\", "/").endswith("shift.csv"):
            raise AssertionError("shift must not read shift.csv back")
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr(dispatcher.core, "shift2graph", spy)
    monkeypatch.setattr(pd, "read_csv", read_csv)
    old = dispatcher.run_job("matrix2shift", params, "session-one", "job-old")
    new = dispatcher.run_job("shift", params, "session-one", "job-new")
    assert old["outputs"] == ["shift.csv"]
    assert new["outputs"] == ["shift.csv", "graph.png"]
    root = data / "sessions" / "session-one" / "results"
    old_csv = root / "job-old" / "shift.csv"
    new_csv = root / "job-new" / "shift.csv"
    assert old_csv.read_bytes() == new_csv.read_bytes()
    graph = root / "job-new" / "graph.png"
    assert graph.is_file() and graph.stat().st_size > 0
    assert len(drawn) == 1
    saved = real_read(new_csv)
    assert drawn[0]["frame"].tolist() == saved["frame"].tolist()
    assert drawn[0]["shift"].tolist() == saved["shift"].tolist()


def test_shift_job_rejects_a_reversed_x_axis(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    with pytest.raises(TrajMapError, match="x_min must be less than x_max"):
        dispatcher.run_job(
            "shift",
            {
                "csv_path": _matrix(data),
                "res1": 1,
                "res2": 1,
                "time1": 2,
                "time2": 3,
                "x_min": 12,
                "x_max": 10,
            },
            "session-one",
            "job-reversed",
        )


def test_shift_job_rejects_a_y_max_of_zero(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    with pytest.raises(TrajMapError, match="y_min must be less than y_max"):
        dispatcher.run_job(
            "shift",
            {
                "csv_path": _matrix(data),
                "res1": 1,
                "res2": 1,
                "time1": 2,
                "time2": 3,
                "y_max": 0,
            },
            "session-one",
            "job-zero",
        )


def test_cleanup_keeps_shift_inputs_including_the_old_names():
    from app.retention import _PATHS_BY_FUNCTION

    assert _PATHS_BY_FUNCTION["shift"] == ("csv_path",)
    assert _PATHS_BY_FUNCTION["matrix2shift"] == ("csv_path",)
    assert _PATHS_BY_FUNCTION["shift2graph"] == ("shift_csv_path",)


def test_a_missing_shift_csv_does_not_leak_a_server_error(monkeypatch, tmp_path):
    _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    with pytest.raises(TrajMapError, match="^The shift CSV was not found.$"):
        dispatcher.run_job(
            "shift2graph",
            {"shift_csv_path": "uploads/missing.csv"},
            "session-one",
            "job-missing-shift",
        )

