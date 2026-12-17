"""Dispatcher: turns {function, params} from the web into function calls and
resolves every path inside the session directory. A map or a shift may
instead read matrix.csv from a finished preprocess job named by csv_from_job.
That file is taken from the parent row, not from the caller's session.
Preprocessing calls Matej Kožić's traj2pdb2csv, and the trajectory map calls
his matrix2map. Average and difference go through the adapter into
matrix_average and matrix_diff. The shift job calls trajmap_core.matrix2shift
and trajmap_core.shift2graph. It writes shift.csv and draws graph.png from
that same series. The x-axis follows the frames unless the caller sets the
limits. The y-axis fits the data unless y_max is set."""

from __future__ import annotations

import math
from typing import Callable

import pandas as pd

from . import trajmap_core as core
from .core_adapter import average, difference, preprocess, render_map
from .errors import TrajMapError
from .. import config, jobs, sessions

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


def _out_path(session_id: str, job_id: str, filename: str) -> str:
    return str(sessions.job_results_dir(session_id, job_id) / filename)


def _as_file_path(session_id: str, key: str, relative) -> str:
    """Resolve one path. A non-string names the parameter instead of a server error."""
    if not isinstance(relative, str):
        raise TrajMapError(f"{key} must be a file path.")
    try:
        return _in_path(session_id, relative)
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


def _whole_number(value, label: str) -> int:
    if isinstance(value, bool) or value is None:
        raise TrajMapError(f"{label} must be a whole number.")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise TrajMapError(f"{label} must be a whole number.") from exc
    if not math.isfinite(number) or not number.is_integer():
        raise TrajMapError(f"{label} must be a whole number.")
    return int(number)


def _finite_number(value, label: str) -> float:
    if isinstance(value, bool) or value is None:
        raise TrajMapError(f"{label} must be a finite number.")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise TrajMapError(f"{label} must be a finite number.") from exc
    if not math.isfinite(number):
        raise TrajMapError(f"{label} must be a finite number.")
    return number


_NICE_STEPS = (
    1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500,
    1000, 2000, 5000, 10000, 20000, 25000, 50000, 100000,
)


def _major_step(span: int) -> int:
    """Nice step that puts about five major ticks across the axis."""
    span = max(int(span), 1)
    steps = [step for step in _NICE_STEPS if step <= span] or [1]

    def tick_count(step: int) -> int:
        return (span // step) + 1

    in_band = [step for step in steps if 4 <= tick_count(step) <= 6]
    pool = in_band or steps
    return min(pool, key=lambda step: (abs(tick_count(step) - 5), -step))


def _minor_step(major: int) -> int:
    """Largest nice step below the major step that divides it."""
    if major <= 1:
        return 1
    for step in reversed(_NICE_STEPS):
        if step < major and major % step == 0:
            return step
    return 1


def _axis_ticks(params: dict, major_key: str, minor_key: str, span: int) -> tuple[int, int]:
    """Use requested tick steps, or choose them from the matrix size."""
    if major_key in params:
        major = _whole_number(params[major_key], major_key)
    else:
        major = _major_step(span)
    if minor_key in params:
        minor = _whole_number(params[minor_key], minor_key)
    else:
        minor = _minor_step(major)
    return major, minor


def _map_color_limits(params: dict, cmap: int) -> tuple[float, float]:
    """Range for matrix2map.

    The core draws whatever vmin and vmax it is given. Seismic maps (1 and 3)
    stay symmetric around zero here, including when only one limit was sent.
    """
    seismic = cmap in (1, 3)
    has_min = "vmin" in params
    has_max = "vmax" in params
    if seismic and has_min != has_max:
        if has_min:
            vmin = _finite_number(params["vmin"], "vmin")
            return vmin, -vmin
        vmax = _finite_number(params["vmax"], "vmax")
        return -vmax, vmax
    if not has_min and not has_max:
        return (-7.0, 7.0) if seismic else (0.0, 7.0)
    vmin = _finite_number(params["vmin"], "vmin") if has_min else 0.0
    vmax = _finite_number(params["vmax"], "vmax") if has_max else 7.0
    return vmin, vmax


_SOURCE_MATRIX = "The source matrix is not available."


def _output_names(job: dict) -> list:
    stored = job.get("outputs") or {}
    names = stored.get("outputs") if isinstance(stored, dict) else None
    if not isinstance(names, list):
        return []
    return names


def _parent_matrix_path(parent_id: str) -> str:
    """matrix.csv of a finished preprocess job, or an error. Never a client path.

    The stored status is what counts. A running child is not expired, and this
    parent may already be past its expiry while that child is still reading.
    """
    if not sessions.is_hex_id(parent_id):
        raise TrajMapError(_SOURCE_MATRIX)
    parent = jobs.get_job(parent_id)
    if (
        parent is None
        or parent.get("function") != "preprocess"
        or parent.get("status") != jobs.STATUS_FINISHED
        or "matrix.csv" not in _output_names(parent)
    ):
        raise TrajMapError(_SOURCE_MATRIX)
    session_id = parent.get("session_id") or ""
    if not sessions.is_hex_id(session_id):
        raise TrajMapError(_SOURCE_MATRIX)
    try:
        results = (config.SESSIONS_DIR / session_id / "results").resolve()
        folder = (results / parent_id).resolve()
        candidate = (folder / "matrix.csv").resolve()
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


def _handle_matrix2map(params: dict, session_id: str, job_id: str) -> dict:
    csv_path = _analysis_csv(params, session_id)
    matrix = core.csv2matrix(csv_path)
    output_path = _out_path(session_id, job_id, "map.png")
    cmap = _whole_number(params.get("cmap", 0), "cmap")
    vmin, vmax = _map_color_limits(params, cmap)

    n_residues, n_frames = matrix.shape
    x_major, x_minor = _axis_ticks(params, "x_major", "x_minor", n_frames)
    y_major, y_minor = _axis_ticks(params, "y_major", "y_minor", n_residues)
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


def _shift_range_error(n_residues: int, n_frames: int) -> TrajMapError:
    last_frame = n_frames + 1
    return TrajMapError(
        f"This matrix has frames 2-{last_frame} and residues 1-{n_residues} "
        "(frame 1 is the empty reference)."
    )


def _adjusted_shift(params: dict, session_id: str) -> pd.DataFrame:
    """Validate the range once and return the series with frames increased by 2.

    The form uses the core's numbers: residue 1 is row 0, frame 2 is column 0.
    The extra 2 is the empty reference frame. Callers write shift.csv from this
    series and draw the graph from it, without reading that file back.
    csv_from_job names a finished preprocess job and is not a path.
    """
    csv_path = _analysis_csv(params, session_id)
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


def _write_shift_csv(shift_data: pd.DataFrame, session_id: str, job_id: str) -> None:
    shift_data.to_csv(_out_path(session_id, job_id, "shift.csv"), index=False)


def _draw_shift_graph(
    shift_data: pd.DataFrame, params: dict, session_id: str, job_id: str
) -> dict:
    """Draw graph.png from the series already in memory."""
    output_path = _out_path(session_id, job_id, "graph.png")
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

    return core.shift2graph(
        shift_data,
        output_path,
        title=params.get("title", ""),
        label=params.get("label", ""),
        y_min=y_min,
        y_max=y_max,
        y_step=_finite_number(params.get("y_step", 1.0), "y_step"),
        y_tick=_finite_number(params.get("y_tick", 0.1), "y_tick"),
        x_min=x_min,
        x_max=x_max,
        x_step=_whole_number(params.get("x_step", 20), "x_step"),
        x_tick=_finite_number(params.get("x_tick", 10.0), "x_tick"),
        roll_avg=_whole_number(params.get("roll_avg", 0), "roll_avg"),
        color=params.get("color", "black"),
        dpi=_whole_number(params.get("dpi", 300), "dpi"),
    )


def _handle_shift(params: dict, session_id: str, job_id: str) -> dict:
    shift_data = _adjusted_shift(params, session_id)
    _write_shift_csv(shift_data, session_id, job_id)
    _draw_shift_graph(shift_data, params, session_id, job_id)
    return {
        "outputs": ["shift.csv", "graph.png"],
        "metadata": {"n_points": len(shift_data)},
    }


def _handle_matrix_average(params: dict, session_id: str, job_id: str) -> dict:
    csv_paths = _session_paths(session_id, params, "csv_paths")
    matrices = [core.csv2matrix(p) for p in csv_paths]
    result = average(matrices)
    output_path = _out_path(session_id, job_id, "average.csv")
    result.to_csv(output_path, index=False)
    return {"outputs": ["average.csv"], "metadata": {"n_matrices": len(matrices)}}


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
