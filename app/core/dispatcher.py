"""Dispatcher: turns {function, params} from the web into function calls and
resolves every path inside the session directory. A map or a shift may
instead read the parent CSV from a finished preprocess, average, or difference
job named by csv_from_job.
That file is taken from the parent row, not from the caller's session.
Preprocessing calls Matej Kožić's traj2pdb2csv, and the trajectory map calls
his matrix2map. Average and difference go through the adapter into
matrix_average and matrix_diff. The shift job calls trajmap_core.matrix2shift
and trajmap_core.shift2graph. It writes shift.csv and draws graph.png from
that same series. The x-axis follows the frames unless the caller sets the
limits. The y-axis fits the data unless y_max is set. Number checks
live in app/validation.py. A later render draws into
results/<job id>/render/<revision>/ and does not replace the first files.
The private names below are aliases."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd

from . import trajmap_core as core
from .core_adapter import average, difference, preprocess, render_map
from .errors import TrajMapError
from .. import config, jobs, sessions
from ..validation import (
    NICE_STEPS as _NICE_STEPS,
    axis_ticks as _axis_ticks,
    finite_number as _finite_number,
    major_step as _major_step,
    map_color_limits as _map_color_limits,
    capped_tick_errors,
    minor_step as _minor_step,
    shift_tick_errors,
    validate_params,
    whole_number as _whole_number,
)

FUNCTION_NAMES = {
    "preprocess",
    "validate_csv",
    "matrix2map",
    "shift",
    "matrix_average",
    "matrix_subtract",
}


def _in_path(session_id: str, relative_path: str) -> str:
    return str(sessions.resolve_within_session(session_id, relative_path))


def _out_path(session_id: str, job_id: str, filename: str, output_dir=None) -> str:
    """A file under the job results, or under output_dir for one render revision."""
    if output_dir is not None:
        return str(Path(output_dir) / filename)
    return str(sessions.job_results_dir(session_id, job_id) / filename)


def _as_file_path(session_id: str, key: str, relative) -> str:
    """Resolve one path or sample ref. A bad value names the parameter."""
    from ..samples import resolve_input, sample_id_of

    if sample_id_of(relative) is None and not isinstance(relative, str):
        raise TrajMapError(f"{key} must be a file path.")
    try:
        return str(resolve_input(session_id, relative))
    except ValueError as exc:
        raise TrajMapError(str(exc)) from exc


def _session_path(session_id: str, params: dict, key: str) -> str:
    """Resolve one session-relative path, or raise a readable TrajMapError."""
    try:
        relative = params[key]
    except KeyError as exc:
        raise TrajMapError(f"{key} is required.") from exc
    return _as_file_path(session_id, key, relative)


def _session_paths(session_id: str, params: dict, key: str) -> list[str]:
    """Resolve a list of session-relative paths."""
    try:
        relatives = params[key]
    except KeyError as exc:
        raise TrajMapError(f"{key} is required.") from exc
    if not isinstance(relatives, list) or not relatives:
        raise TrajMapError(f"{key} is required.")
    return [_as_file_path(session_id, key, relative) for relative in relatives]


def run_job(function: str, params: dict, session_id: str, job_id: str) -> dict:
    """Run one job. Returns a dict with 'outputs' (paths inside results/<job_id>/)
    and, when useful, 'metadata'. Raises TrajMapError for expected failures.
    The worker stores that as status 'failed'."""
    if function not in FUNCTION_NAMES:
        raise TrajMapError(f"Unknown function: {function}")

    handler: Callable[[dict, str, str], dict] = _HANDLERS[function]
    return handler(params, session_id, job_id)


def _handle_preprocess(params: dict, session_id: str, job_id: str) -> dict:
    if "topology_path" not in params or "trajectory_path" not in params:
        raise TrajMapError("topology_path and trajectory_path are required.")
    topology = _as_file_path(session_id, "topology_path", params["topology_path"])
    trajectory = _as_file_path(session_id, "trajectory_path", params["trajectory_path"])

    try:
        stride = int(params.get("stride", 1))
    except (TypeError, ValueError) as exc:
        raise TrajMapError("Stride must be a whole number.") from exc

    output_path = _out_path(session_id, job_id, "matrix.csv")
    workdir = sessions.job_results_dir(session_id, job_id)
    meta = preprocess(
        topology,
        trajectory,
        stride,
        params.get("molecule"),
        output_path,
        workdir,
    )
    # The core writes this aligned trajectory in the job directory. It is not
    # the uploaded file. List it only when that write happened.
    outputs = ["matrix.csv"]
    if (workdir / "traj2pdb_output.pdb").is_file():
        outputs.append("traj2pdb_output.pdb")
    return {"outputs": outputs, "metadata": meta}


def _handle_validate_csv(params: dict, session_id: str, job_id: str) -> dict:
    csv_path = _session_path(session_id, params, "csv_path")
    matrix = core.csv2matrix(csv_path)
    return {
        "outputs": [],
        "metadata": {"n_residues": matrix.shape[0], "n_frames": matrix.shape[1]},
    }


_SOURCE_MATRIX = "The source matrix is not available."


def _output_names(job: dict) -> list:
    stored = job.get("outputs") or {}
    names = stored.get("outputs") if isinstance(stored, dict) else None
    if not isinstance(names, list):
        return []
    return names


_PARENT_CSV = {
    "preprocess": "matrix.csv",
    "matrix_average": "average.csv",
    "matrix_subtract": "difference.csv",
}


def _parent_matrix_path(parent_id: str) -> str:
    """CSV of a finished preprocess, average, or difference job, or an error.

    Never a client path. The stored status is what counts. A running child is
    not expired, and this parent may already be past its expiry while that
    child is still reading.
    """
    if not sessions.is_hex_id(parent_id):
        raise TrajMapError(_SOURCE_MATRIX)
    parent = jobs.get_job(parent_id)
    name = _PARENT_CSV.get(parent.get("function") if parent else None)
    if (
        parent is None
        or not name
        or parent.get("status") != jobs.STATUS_FINISHED
        or name not in _output_names(parent)
    ):
        raise TrajMapError(_SOURCE_MATRIX)
    session_id = parent.get("session_id") or ""
    if not sessions.is_hex_id(session_id):
        raise TrajMapError(_SOURCE_MATRIX)
    try:
        results = (config.SESSIONS_DIR / session_id / "results").resolve()
        folder = (results / parent_id).resolve()
        candidate = (folder / name).resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise TrajMapError(_SOURCE_MATRIX) from exc
    if results not in folder.parents or folder not in candidate.parents:
        raise TrajMapError(_SOURCE_MATRIX)
    if not candidate.is_file():
        raise TrajMapError(_SOURCE_MATRIX)
    return str(candidate)


def _analysis_csv(params: dict, session_id: str) -> str:
    """The matrix for a map or a shift. csv_from_job wins and does not fall back."""
    if "csv_from_job" in params:
        parent_id = params.get("csv_from_job")
        if not isinstance(parent_id, str):
            raise TrajMapError(_SOURCE_MATRIX)
        return _parent_matrix_path(parent_id)
    return _session_path(session_id, params, "csv_path")


def _handle_matrix2map(params: dict, session_id: str, job_id: str, output_dir=None) -> dict:
    csv_path = _analysis_csv(params, session_id)
    matrix = core.csv2matrix(csv_path)
    output_path = _out_path(session_id, job_id, "map.png", output_dir)
    cmap = _whole_number(params.get("cmap", 0), "cmap")
    vmin, vmax = _map_color_limits(params, cmap)

    n_residues, n_frames = matrix.shape
    x_major, x_minor = _axis_ticks(params, "x_major", "x_minor", n_frames)
    y_major, y_minor = _axis_ticks(params, "y_major", "y_minor", n_residues)
    # Automatic ticks stay as axis_ticks chose them. An explicit major step
    # also caps the minor step derived from it. A non-positive step is still
    # reported by render_map.
    _reject_dense_map_ticks(params, n_residues, n_frames)
    meta = render_map(
        matrix,
        output_path,
        params.get("title", ""),
        x_major=x_major,
        x_minor=x_minor,
        y_major=y_major,
        y_minor=y_minor,
        vmin=vmin,
        vmax=vmax,
        cmap=cmap,
        aspect=_whole_number(params.get("aspect", 0), "aspect"),
    )
    return {"outputs": ["map.png"], "metadata": meta}


def _reject_dense_map_ticks(params: dict, n_residues: int, n_frames: int) -> None:
    """Fail a map job whose tick step would draw too many marks.

    The x count includes the reference column and the core's pad column,
    because those are in the row matplotlib labels. A minor mark that sits
    on a major mark is not counted. A minor step derived from an explicit
    major step is counted too.
    """
    found = capped_tick_errors(
        params, x_span=n_frames + 2, y_span=n_residues,
    )
    if found:
        raise TrajMapError(next(iter(found.values())))


def _shift_range_error(n_residues: int, n_frames: int) -> TrajMapError:
    last_frame = n_frames + 1
    return TrajMapError(
        f"This matrix has frames 2-{last_frame} and residues 1-{n_residues} "
        "(frame 1 is the empty reference)."
    )


def _shift_series(csv_path: str, params: dict) -> pd.DataFrame:
    """Shift series for one matrix file. Frames are the form numbers, from 2."""
    matrix = core.csv2matrix(csv_path)
    n_residues, n_frames = matrix.shape
    res1 = _whole_number(params.get("res1"), "res1")
    res2 = _whole_number(params.get("res2"), "res2")
    frame1 = _whole_number(params.get("time1"), "time1")
    frame2 = _whole_number(params.get("time2"), "time2")
    if not (
        n_frames >= 1
        and 1 <= res1 <= res2 <= n_residues
        and 2 <= frame1 <= frame2 <= n_frames + 1
    ):
        raise _shift_range_error(n_residues, n_frames)

    shift_data = core.matrix2shift(
        matrix,
        res1=res1 - 1,
        res2=res2 - 1,
        time1=frame1 - 2,
        time2=frame2 - 2,
    )
    shift_data = shift_data.copy()
    shift_data["frame"] = shift_data["frame"] + 2
    return shift_data


def _adjusted_shift(params: dict, session_id: str) -> pd.DataFrame:
    """Validate the range once and return the series with frames increased by 2.

    The form uses the core's numbers: residue 1 is row 0, frame 2 is column 0.
    The extra 2 is the empty reference frame. Callers write shift.csv from this
    series and draw the graph from it, without reading that file back.
    csv_from_job names a finished preprocess, average, or difference job and is not a path.
    """
    return _shift_series(_analysis_csv(params, session_id), params)


def _write_shift_csv(
    shift_data: pd.DataFrame, session_id: str, job_id: str, output_dir=None
) -> None:
    shift_data.to_csv(_out_path(session_id, job_id, "shift.csv", output_dir), index=False)


def _auto_shift_y_max(shift_data: pd.DataFrame, y_min: float, y_step: float, roll_avg: int):
    """The automatic top shift2graph will use, or None when nothing is finite.

    The formula matches trajmap_core.shift2graph. A missing finite value is
    left for that function to reject.
    """
    values = shift_data["shift"].astype("float64")
    draw_rolling = len(shift_data) > 1 and roll_avg >= 1
    finite = values.to_numpy()
    finite = finite[np.isfinite(finite)]
    if draw_rolling:
        rolled = values.rolling(roll_avg).mean().to_numpy()
        finite = np.concatenate((finite, rolled[np.isfinite(rolled)]))
    if finite.size == 0:
        return None
    data_max = float(np.max(finite))
    target = data_max + 0.05 * (data_max - y_min)
    steps = math.ceil((target - y_min) / y_step - 1e-12)
    if steps < 1:
        steps = 1
    return y_min + steps * y_step


def _draw_shift_graph(
    shift_data: pd.DataFrame, params: dict, session_id: str, job_id: str, output_dir=None
) -> dict:
    """Draw graph.png from the series already in memory."""
    output_path = _out_path(session_id, job_id, "graph.png", output_dir)
    # Submit rejects these. A job stored before that check, or a direct
    # worker call, still stops here instead of failing inside matplotlib.
    if "dpi" in params and _whole_number(params["dpi"], "dpi") <= 0:
        raise TrajMapError("dpi must be greater than 0.")
    if "x_tick" in params and _finite_number(params["x_tick"], "x_tick") <= 0:
        raise TrajMapError("x_tick must be greater than 0.")
    if "y_tick" in params and _finite_number(params["y_tick"], "y_tick") <= 0:
        raise TrajMapError("y_tick must be greater than 0.")
    x_min_given = "x_min" in params
    x_max_given = "x_max" in params
    x_min = (
        _finite_number(params["x_min"], "x_min")
        if x_min_given
        else float(shift_data["frame"].min())
    )
    x_max = (
        _finite_number(params["x_max"], "x_max")
        if x_max_given
        else float(shift_data["frame"].max())
    )
    if not x_min_given and not x_max_given and x_min == x_max:
        x_min -= 0.5
        x_max += 0.5
    elif x_min >= x_max:
        raise TrajMapError("x_min must be less than x_max.")

    y_min = _finite_number(params.get("y_min", 0.0), "y_min")
    if "y_max" in params:
        y_max = _finite_number(params["y_max"], "y_max")
        if y_min >= y_max:
            raise TrajMapError("y_min must be less than y_max.")
    else:
        y_max = None

    y_step = _finite_number(params.get("y_step", 1.0), "y_step")
    roll_avg = _whole_number(params.get("roll_avg", 0), "roll_avg")
    drawn_y_max = y_max
    if drawn_y_max is None and y_step > 0:
        drawn_y_max = _auto_shift_y_max(shift_data, y_min, y_step, roll_avg)
    dense = shift_tick_errors(
        params, x_min=x_min, x_max=x_max, y_min=y_min, y_max=drawn_y_max,
    )
    if dense:
        raise TrajMapError(next(iter(dense.values())))

    return core.shift2graph(
        shift_data,
        output_path,
        title=params.get("title", ""),
        label=params.get("label", ""),
        y_min=y_min,
        y_max=y_max,
        y_step=y_step,
        y_tick=_finite_number(params.get("y_tick", 0.1), "y_tick"),
        x_min=x_min,
        x_max=x_max,
        x_step=_whole_number(params.get("x_step", 20), "x_step"),
        x_tick=_finite_number(params.get("x_tick", 10.0), "x_tick"),
        roll_avg=roll_avg,
        color=params.get("color", "black"),
        dpi=_whole_number(params.get("dpi", 300), "dpi"),
    )


def _handle_shift(params: dict, session_id: str, job_id: str, output_dir=None) -> dict:
    shift_data = _adjusted_shift(params, session_id)
    _write_shift_csv(shift_data, session_id, job_id, output_dir)
    _draw_shift_graph(shift_data, params, session_id, job_id, output_dir)
    return {
        "outputs": ["shift.csv", "graph.png"],
        "metadata": {"n_points": len(shift_data)},
    }


def _handle_matrix_average(params: dict, session_id: str, job_id: str) -> dict:
    csv_paths = _session_paths(session_id, params, "csv_paths")
    matrices = [core.csv2matrix(p) for p in csv_paths]
    # average() still rejects one matrix. The cap is read here, so a job
    # queued under a higher setting fails when that setting is lowered.
    if len(matrices) > config.MAX_AVERAGE_MATRICES:
        raise TrajMapError(
            f"You can average at most {config.MAX_AVERAGE_MATRICES} matrices."
        )
    result = average(matrices)
    output_path = _out_path(session_id, job_id, "average.csv")
    result.to_csv(output_path, index=False)
    return {
        "outputs": ["average.csv"],
        "metadata": {
            "n_matrices": len(matrices),
            "n_residues": int(result.shape[0]),
            "n_frames": int(result.shape[1]),
        },
    }


def _handle_matrix_subtract(params: dict, session_id: str, job_id: str) -> dict:
    path_a = _session_path(session_id, params, "csv_path_a")
    path_b = _session_path(session_id, params, "csv_path_b")
    matrix_a = core.csv2matrix(path_a)
    matrix_b = core.csv2matrix(path_b)
    result = difference(matrix_a, matrix_b)
    output_path = _out_path(session_id, job_id, "difference.csv")
    result.to_csv(output_path, index=False)
    return {"outputs": ["difference.csv"], "metadata": {}}


_HANDLERS: dict[str, Callable[[dict, str, str], dict]] = {
    "preprocess": _handle_preprocess,
    "validate_csv": _handle_validate_csv,
    "matrix2map": _handle_matrix2map,
    "shift": _handle_shift,
    "matrix_average": _handle_matrix_average,
    "matrix_subtract": _handle_matrix_subtract,
}

_RENDER_PATH_KEYS = {"csv_path", "csv_from_job", "topology_path", "trajectory_path"}


def _merged_render_params(job_params: dict, render_params: dict) -> dict:
    """Job params overlaid by the request. Path keys in the request are ignored.

    A null value removes that key, so an emptied optional field returns to
    the automatic default even when the original job set a value. A key that
    is absent leaves the job value. The stored request stays the caller's
    dict. This dict is only what is drawn.
    """
    merged = dict(job_params or {})
    if isinstance(render_params, dict):
        for key, value in render_params.items():
            if key in _RENDER_PATH_KEYS:
                continue
            if value is None:
                merged.pop(key, None)
            else:
                merged[key] = value
    return merged


def _require_renderable(job: dict, function: str) -> None:
    if job.get("function") not in ("matrix2map", "shift") or job.get("function") != function:
        raise TrajMapError("This job does not support rendering.")
    if job.get("status") != jobs.STATUS_FINISHED:
        raise TrajMapError("Only a finished job can be rendered.")


def _revision_dir(session_id: str, job_id: str, revision: int) -> Path:
    folder = sessions.job_results_dir(session_id, job_id) / "render" / str(int(revision))
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _draw_revision(job: dict, revision: int, params: dict, function: str) -> dict:
    _require_renderable(job, function)
    merged = _merged_render_params(job.get("params") or {}, params)
    matrix = core.csv2matrix(_analysis_csv(job.get("params") or {}, job["session_id"]))
    errors = validate_params(function, merged, dims=matrix.shape, matrix_from_parent=True)
    if errors:
        raise TrajMapError(next(iter(errors.values())))
    dest = _revision_dir(job["session_id"], job["id"], revision)
    if function == "matrix2map":
        return _handle_matrix2map(merged, job["session_id"], job["id"], dest)
    return _handle_shift(merged, job["session_id"], job["id"], dest)


def draw_map_revision(job: dict, revision: int, params: dict) -> dict:
    """Draw map.png for one revision. The original map.png is not replaced."""
    return _draw_revision(job, revision, params, "matrix2map")


def draw_shift_revision(job: dict, revision: int, params: dict) -> dict:
    """Draw shift.csv and graph.png for one revision."""
    return _draw_revision(job, revision, params, "shift")


PREVIEW_ANALYSES = ("map", "shift", "average")


def preview_revision_dir(preview_id: str, analysis: str, revision: int) -> Path:
    """Folder for one example preview revision. Does not create it."""
    return (
        Path(config.DATA_DIR)
        / "sample-previews"
        / preview_id
        / analysis
        / str(int(revision))
    )


def _preview_matrix_path(analysis: str) -> str:
    from ..samples import example_output_path, path_for

    if analysis == "average":
        path = example_output_path("average", "average.csv")
        if path is None:
            raise TrajMapError("The example matrix is missing.")
        return str(path)
    path = path_for("protein_matrix")
    if path is None:
        raise TrajMapError("The example matrix is missing.")
    return str(path)


def draw_example_preview(analysis: str, preview_id: str, revision: int, params: dict) -> dict:
    """Draw one example preview. Published example files are not replaced.

    Map and average write map.png. Shift writes shift.csv and graph.png.
    The matrix is the catalog protein matrix, or the published average CSV.
    """
    if analysis not in PREVIEW_ANALYSES:
        raise TrajMapError("This example does not support rendering.")
    if not sessions.is_hex_id(preview_id):
        raise TrajMapError("Preview was not found.")
    recipe = EXAMPLE_RECIPES[analysis]
    merged = _merged_render_params(recipe["parameters"], params or {})
    csv_path = _preview_matrix_path(analysis)
    matrix = core.csv2matrix(csv_path)
    function = "shift" if analysis == "shift" else "matrix2map"
    errors = validate_params(function, merged, dims=matrix.shape, matrix_from_parent=True)
    if errors:
        raise TrajMapError(next(iter(errors.values())))
    dest = preview_revision_dir(preview_id, analysis, revision)
    dest.mkdir(parents=True, exist_ok=True)
    if analysis == "shift":
        series = _shift_series(csv_path, merged)
        series.to_csv(dest / "shift.csv", index=False)
        _draw_shift_graph(series, merged, "", "", dest)
        return {"outputs": ["shift.csv", "graph.png"], "metadata": {"n_points": len(series)}}
    _draw_example_map(csv_path, str(dest / "map.png"), merged)
    return {"outputs": ["map.png"], "metadata": {}}


EXAMPLE_KEYS = ("preprocessing", "map", "shift", "average", "difference")

# Recipe presets. Map lists are the core's matrix2map numbers.
# The shift uses the web form: residues 46-47 and frames 2-51.
EXAMPLE_RECIPES = {
    "preprocessing": {
        "inputs": ["test_protein"],
        "parameters": {"molecule": "protein", "stride": 1},
    },
    "map": {
        "inputs": ["protein_matrix"],
        "parameters": {
            "x_major": 20, "x_minor": 10, "y_major": 5, "y_minor": 1,
            "vmin": 0, "vmax": 5, "cmap": 0, "aspect": 0,
            "title": "Map of a single-chain protein",
        },
    },
    "shift": {
        "inputs": ["protein_matrix"],
        "parameters": {
            "res1": 46, "res2": 47, "time1": 2, "time2": 51,
            "y_min": 0, "y_max": 2, "y_step": 0.5, "y_tick": 0.1,
            "x_step": 5, "x_tick": 1, "roll_avg": 3, "color": "purple",
            "title": "Shift graph residues 46-47", "label": "res 46-47",
        },
    },
    "average": {
        "inputs": ["avg1A", "avg2A", "avg3A"],
        "parameters": {
            "x_major": 20, "x_minor": 5, "y_major": 5, "y_minor": 1,
            "vmin": 0, "vmax": 10, "cmap": 2, "aspect": 0,
            "title": "Average of three DNA replicas",
        },
    },
    "difference": {
        "inputs": ["avg_30223", "avg_30671"],
        "parameters": {},
    },
}


def _example_input(sample_id: str) -> str:
    from ..samples import path_for

    path = path_for(sample_id)
    if path is None:
        raise TrajMapError(f"Sample file is missing: {sample_id}")
    return str(path)


def _draw_example_map(csv_path: str, output_path: str, params: dict) -> None:
    matrix = core.csv2matrix(csv_path)
    cmap = _whole_number(params.get("cmap", 0), "cmap")
    vmin, vmax = _map_color_limits(params, cmap)
    n_residues, n_frames = matrix.shape
    x_major, x_minor = _axis_ticks(params, "x_major", "x_minor", n_frames)
    y_major, y_minor = _axis_ticks(params, "y_major", "y_minor", n_residues)
    _reject_dense_map_ticks(params, n_residues, n_frames)
    render_map(
        matrix,
        output_path,
        params.get("title", ""),
        x_major=x_major,
        x_minor=x_minor,
        y_major=y_major,
        y_minor=y_minor,
        vmin=vmin,
        vmax=vmax,
        cmap=cmap,
        aspect=_whole_number(params.get("aspect", 0), "aspect"),
    )


def run_example(analysis: str, output_dir) -> list[str]:
    """Write one recipe into output_dir. Does not create a session or a job.

    Preprocessing runs in a work folder under output_dir. The core's
    traj2pdb_output.pdb stays in that folder and is not a published output.
    """
    if analysis not in EXAMPLE_RECIPES:
        raise TrajMapError(f"Unknown example: {analysis}")
    folder = Path(output_dir)
    folder.mkdir(parents=True, exist_ok=True)
    recipe = EXAMPLE_RECIPES[analysis]
    params = dict(recipe["parameters"])
    if analysis == "preprocessing":
        pdb = _example_input("test_protein")
        work = folder / "_work"
        work.mkdir(parents=True, exist_ok=True)
        preprocess(pdb, pdb, 1, "protein", str(folder / "matrix.csv"), str(work))
        return ["matrix.csv"]
    if analysis == "map":
        _draw_example_map(_example_input("protein_matrix"), str(folder / "map.png"), params)
        return ["map.png"]
    if analysis == "shift":
        series = _shift_series(_example_input("protein_matrix"), params)
        series.to_csv(folder / "shift.csv", index=False)
        _draw_shift_graph(series, params, "", "", folder)
        return ["shift.csv", "graph.png"]
    if analysis == "average":
        frames = [core.csv2matrix(_example_input(sample_id)) for sample_id in recipe["inputs"]]
        averaged = average(frames)
        csv_path = folder / "average.csv"
        averaged.to_csv(csv_path, index=False)
        _draw_example_map(str(csv_path), str(folder / "map.png"), params)
        return ["average.csv", "map.png"]
    left = core.csv2matrix(_example_input("avg_30223"))
    right = core.csv2matrix(_example_input("avg_30671"))
    difference(left, right).to_csv(folder / "difference.csv", index=False)
    return ["difference.csv"]
