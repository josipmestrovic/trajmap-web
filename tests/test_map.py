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

    result = render_map(matrix, out, "Title", **_map_kwargs(cmap=5))

    call = calls[0]
    assert call["params"] == [25, 5, 20, 5, 0.0, 7.0, 2, "Greys", 0]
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
    assert seen[0]["title"] == "Cast"
