import struct
import sys
import types
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
import pytest

from app.core.core_adapter import render_map
from app.core.errors import TrajMapError


def _map_kwargs(**overrides):
    values = {
        "x_major": 25,
        "x_minor": 5,
        "y_major": 20,
        "y_minor": 5,
        "vmin": 0.0,
        "vmax": 7.0,
        "cmap": 0,
        "aspect": 0,
    }
    values.update(overrides)
    return values


def _png_size(path: Path) -> tuple[int, int]:
    data = path.read_bytes()
    assert data[12:16] == b"IHDR"
    return struct.unpack(">II", data[16:24])


def _install_core_stub(monkeypatch, calls):
    fake = types.ModuleType("TM_CORE")

    def matrix2map(matrix, savefig, title, params):
        plt.figure()
        calls.append({
            "matrix": np.array(matrix, copy=True),
            "savefig": savefig,
            "title": title,
            "params": list(params),
        })
        Path(savefig).write_bytes(b"png-stub")

    fake.matrix2map = matrix2map
    monkeypatch.setitem(sys.modules, "mdtraj", types.ModuleType("mdtraj"))
    monkeypatch.setitem(sys.modules, "TM_CORE", fake)


def test_render_map_passes_core_params_and_closes_figures(monkeypatch, tmp_path):
    calls = []
    _install_core_stub(monkeypatch, calls)
    matrix = np.arange(6, dtype=float).reshape(2, 3)
    out = tmp_path / "map.png"

    result = render_map(matrix, out, "Title", **_map_kwargs(cmap=4))

    call = calls[0]
    assert call["params"] == [25, 5, 20, 5, 0.0, 7.0, 2, 4, 0]
    assert type(call["params"][7]) is int
    assert call["matrix"].shape == (2, 4)
    assert np.isnan(call["matrix"][:, 0]).all()
    assert call["matrix"][0, 1] == 0
    assert call["title"] == "Title"
    assert Path(call["savefig"]).is_absolute()
    assert result == {"n_residues": 2, "n_frames": 3}
    assert plt.get_fignums() == []


def _draw_with_real_core(monkeypatch):
    """Import TM_CORE against a mdtraj stub, then put the old module back."""
    previous = sys.modules.get("TM_CORE")
    monkeypatch.setitem(sys.modules, "mdtraj", types.ModuleType("mdtraj"))
    sys.modules.pop("TM_CORE", None)

    def restore():
        sys.modules.pop("TM_CORE", None)
        if previous is not None:
            sys.modules["TM_CORE"] = previous

    return restore


def test_render_map_draws_a_wide_png(monkeypatch, tmp_path):
    restore = _draw_with_real_core(monkeypatch)
    try:
        out = tmp_path / "map.png"
        result = render_map(np.ones((12, 20)), out, "wide", **_map_kwargs())
        width, _height = _png_size(out)
        assert width > 3000
        assert result == {"n_residues": 12, "n_frames": 20}
        assert plt.get_fignums() == []
    finally:
        restore()


def test_failed_draw_closes_figures_and_the_next_draw_works(monkeypatch, tmp_path):
    restore = _draw_with_real_core(monkeypatch)
    try:
        missing = tmp_path / "no-such-dir" / "map.png"
        with pytest.raises(TrajMapError, match="Could not draw the trajectory map"):
            render_map(np.ones((12, 4)), missing, "bad", **_map_kwargs())
        assert plt.get_fignums() == []

        out = tmp_path / "map.png"
        result = render_map(np.ones((12, 4)), out, "good", **_map_kwargs())
        assert out.is_file()
        assert result["n_frames"] == 4
        assert plt.get_fignums() == []
    finally:
        restore()


@pytest.mark.parametrize(
    ("overrides", "match"),
    [
        ({"cmap": 6}, "cmap"),
        ({"vmin": 7, "vmax": 7}, "vmin"),
        ({"x_major": 0}, "x_major"),
    ],
)
def test_render_map_rejects_bad_parameters(overrides, match):
    with pytest.raises(TrajMapError, match=match):
        render_map(np.ones((2, 2)), "map.png", "title", **_map_kwargs(**overrides))


def _point_data_at(monkeypatch, tmp_path):
    from app import config

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SESSIONS_DIR", data / "sessions")
    monkeypatch.setattr(config, "SAMPLE_DIR", data / "sample")
    monkeypatch.setattr(config, "DB_PATH", data / "trajmap.db")
    return data


def test_dispatcher_casts_map_parameters(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    session_id = "session-one"
    uploads = data / "sessions" / session_id / "uploads"
    uploads.mkdir(parents=True)
    (uploads / "matrix.csv").write_text("0,1\n1.5,2.5\n", encoding="utf-8")
    seen = []

    def fake_render_map(matrix, out_png, title, **kwargs):
        seen.append({"out_png": Path(out_png), "title": title, **kwargs})
        Path(out_png).write_bytes(b"png")
        return {"n_residues": 1, "n_frames": 2}

    monkeypatch.setattr(dispatcher, "render_map", fake_render_map)
    result = dispatcher.run_job(
        "matrix2map",
        {"csv_path": "uploads/matrix.csv", "title": "Cast", "x_major": "25"},
        session_id,
        "job-one",
    )

    assert result["outputs"] == ["map.png"]
    assert seen[0]["out_png"] == (
        data / "sessions" / session_id / "results" / "job-one" / "map.png"
    )
    assert type(seen[0]["x_major"]) is int
    assert seen[0]["x_major"] == 25
    assert seen[0]["cmap"] == 0
    assert seen[0]["vmin"] == 0.0
    assert seen[0]["vmax"] == 7.0
    assert seen[0]["title"] == "Cast"


def _map_job(monkeypatch, tmp_path, text, params, job_id="job-ticks"):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    uploads = data / "sessions" / "session-one" / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    (uploads / "matrix.csv").write_text(text, encoding="utf-8")
    seen = []

    def fake_render_map(matrix, out_png, title, **kwargs):
        seen.append(kwargs)
        Path(out_png).write_bytes(b"png")
        return {"n_residues": matrix.shape[0], "n_frames": matrix.shape[1]}

    monkeypatch.setattr(dispatcher, "render_map", fake_render_map)
    dispatcher.run_job(
        "matrix2map",
        {"csv_path": "uploads/matrix.csv", "title": "Ticks", **params},
        "session-one",
        job_id,
    )
    return seen[0]


def test_a_short_matrix_gets_more_than_one_x_tick(monkeypatch, tmp_path):
    text = "\n".join(["1,2,3"] * 4) + "\n"
    chosen = _map_job(monkeypatch, tmp_path, text, {})
    assert chosen["x_major"] == 1
    assert (3 // chosen["x_major"]) + 1 > 1
    assert chosen["x_major"] % chosen["x_minor"] == 0

    explicit = _map_job(monkeypatch, tmp_path, text, {"x_major": 25}, "job-explicit")
    assert explicit["x_major"] == 25


def test_a_fifty_frame_matrix_gets_about_five_ticks(monkeypatch, tmp_path):
    row = ",".join(str(index) for index in range(50))
    text = "\n".join([row] * 10) + "\n"
    chosen = _map_job(monkeypatch, tmp_path, text, {})
    assert 4 <= (50 // chosen["x_major"]) + 1 <= 6
    assert chosen["x_major"] % chosen["x_minor"] == 0
    assert 4 <= (10 // chosen["y_major"]) + 1 <= 6


def test_a_hundred_thousand_frame_axis_gets_about_five_ticks():
    # csv2matrix rejects a matrix wider than 10000, so this checks the choice.
    from app.core.dispatcher import _axis_ticks

    major, minor = _axis_ticks({}, "x_major", "x_minor", 100_000)
    assert 4 <= (100_000 // major) + 1 <= 6
    assert major % minor == 0


@pytest.mark.parametrize("cmap_code", [0, 1, 2, 3, 4])
def test_render_map_passes_core_colormap_codes_as_ints(monkeypatch, tmp_path, cmap_code):
    calls = []
    _install_core_stub(monkeypatch, calls)
    limits = {"vmin": -7.0, "vmax": 7.0} if cmap_code in (1, 3) else {}
    render_map(np.ones((2, 2)), tmp_path / "map.png", "title", **_map_kwargs(cmap=cmap_code, **limits))
    assert calls[0]["params"][7] == cmap_code
    assert type(calls[0]["params"][7]) is int


@pytest.mark.parametrize("cmap_code", [5, 6, -1, 666, 1.5, True, "1"])
def test_render_map_rejects_a_colormap_outside_the_core(monkeypatch, tmp_path, cmap_code):
    calls = []
    _install_core_stub(monkeypatch, calls)
    with pytest.raises(TrajMapError, match="cmap must be a whole number from 0 to 4"):
        render_map(np.ones((2, 2)), tmp_path / "map.png", "title", **_map_kwargs(cmap=cmap_code))
    assert calls == []


@pytest.mark.parametrize("cmap_code", [1, 3])
def test_seismic_range_must_be_symmetric(monkeypatch, tmp_path, cmap_code):
    calls = []
    _install_core_stub(monkeypatch, calls)
    with pytest.raises(TrajMapError, match="symmetric around zero"):
        render_map(np.ones((2, 2)), tmp_path / "bad.png", "title", **_map_kwargs(cmap=cmap_code, vmin=0, vmax=7))
    assert calls == []

    render_map(np.ones((2, 2)), tmp_path / "ok.png", "title", **_map_kwargs(cmap=cmap_code, vmin=-7, vmax=7))
    assert calls[0]["params"][4] == -7.0
    assert calls[0]["params"][5] == 7.0


def test_magma_still_accepts_a_positive_range(monkeypatch, tmp_path):
    calls = []
    _install_core_stub(monkeypatch, calls)
    render_map(np.ones((2, 2)), tmp_path / "map.png", "title", **_map_kwargs(cmap=0, vmin=0, vmax=7))
    assert calls[0]["params"][4] == 0.0
    assert calls[0]["params"][5] == 7.0


def test_zero_matrix_reaches_the_core_with_a_symmetric_range(monkeypatch, tmp_path):
    calls = []
    _install_core_stub(monkeypatch, calls)
    result = render_map(np.zeros((3, 4)), tmp_path / "zero.png", "difference", **_map_kwargs(cmap=1, vmin=-7, vmax=7))
    vmin, vmax = calls[0]["params"][4], calls[0]["params"][5]
    assert vmin == -vmax
    assert vmax > 0
    assert result == {"n_residues": 3, "n_frames": 4}


def _run_map_job(monkeypatch, tmp_path, params, job_id="job-limits"):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    session_id = "session-one"
    uploads = data / "sessions" / session_id / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    (uploads / "matrix.csv").write_text("0,1\n1.5,2.5\n", encoding="utf-8")
    seen = []

    def fake_render_map(matrix, out_png, title, **kwargs):
        seen.append(kwargs)
        Path(out_png).write_bytes(b"png")
        return {"n_residues": 1, "n_frames": 2}

    monkeypatch.setattr(dispatcher, "render_map", fake_render_map)
    dispatcher.run_job(
        "matrix2map",
        {"csv_path": "uploads/matrix.csv", **params},
        session_id,
        job_id,
    )
    return seen[0]


def test_dispatcher_defaults_seismic_limits_and_keeps_magma(monkeypatch, tmp_path):
    magma = _run_map_job(monkeypatch, tmp_path, {"cmap": 0}, "job-magma")
    assert magma["vmin"] == 0.0 and magma["vmax"] == 7.0

    seismic = _run_map_job(monkeypatch, tmp_path, {"cmap": 1}, "job-seismic")
    assert seismic["vmin"] == -7.0 and seismic["vmax"] == 7.0

    capped = _run_map_job(monkeypatch, tmp_path, {"cmap": 3}, "job-capped")
    assert capped["vmin"] == -7.0 and capped["vmax"] == 7.0

    from_text = _run_map_job(monkeypatch, tmp_path, {"cmap": "1"}, "job-text")
    assert from_text["cmap"] == 1
    assert type(from_text["cmap"]) is int
    assert from_text["vmin"] == -7.0 and from_text["vmax"] == 7.0


def test_dispatcher_mirrors_a_single_seismic_limit(monkeypatch, tmp_path):
    seen = _run_map_job(monkeypatch, tmp_path, {"cmap": 1, "vmin": -5})
    assert seen["vmin"] == -5.0
    assert seen["vmax"] == 5.0
