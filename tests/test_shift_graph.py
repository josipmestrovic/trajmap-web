from pathlib import Path

import pandas as pd
import pytest
from matplotlib.figure import Figure

from app import config, sessions
from app.core.dispatcher import run_job


@pytest.mark.parametrize(
    ("shifts", "params", "top", "expanded"),
    [
        ([1.0, 3.0, 6.35, 5.2], {}, 7.0, True),
        ([1.0, 3.0, 5.0, 4.0], {}, 5.0, False),
        ([1.0, 3.0, 6.35, 5.2], {"y_max": 5.0}, 5.0, False),
        ([float("nan")] * 4, {}, 5.0, False),
        ([1.0, float("nan"), 6.35, 5.2], {}, 7.0, True),
        ([1.0, 3.0, 200_000.0, 5.2], {}, None, True),
    ],
)
def test_graph_job_scales_only_automatic_limits(monkeypatch, tmp_path, shifts, params, top, expanded):
    monkeypatch.setattr(config, "SESSIONS_DIR", tmp_path)
    session_id, job_id = "test-session", "test-job"
    csv_path = "uploads/shift.csv"
    pd.DataFrame({"frame": range(len(shifts)), "shift": shifts}).to_csv(
        sessions.session_dir(session_id) / csv_path, index=False
    )
    saved_axes = []
    original_savefig = Figure.savefig

    def capture_axes(figure, *args, **kwargs):
        axes = figure.axes[0]
        saved_axes.append((axes.get_ylim(), axes.get_yticks(), axes.get_legend_handles_labels()[1]))
        return original_savefig(figure, *args, **kwargs)

    monkeypatch.setattr(Figure, "savefig", capture_axes)
    result = run_job(
        "shift2graph",
        {"shift_csv_path": csv_path, "label": "region", "roll_avg": 2, "dpi": 35, **params},
        session_id,
        job_id,
    )

    assert result["outputs"] == ["graph.png"]
    assert Path(result["metadata"]["output_path"]).read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    [(limits, ticks, legend)] = saved_axes
    assert limits[0] == 0.0
    if top is None:
        assert limits[1] > max(shifts)
    else:
        assert limits[1] == top
    if expanded:
        assert ticks[-1] == limits[1]
        assert len(ticks) <= 101
    assert legend == ["region", "Rolling average"]
