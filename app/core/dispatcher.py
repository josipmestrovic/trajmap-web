"""Dispatcher: turns {function, params} from the web into function calls and
resolves every path inside the session directory. Preprocessing calls Matej
Kožić's traj2pdb2csv, and the trajectory map calls his matrix2map. Shift,
average, and difference stay in trajmap_core."""

from __future__ import annotations

from typing import Callable

import pandas as pd

from . import trajmap_core as core
from .core_adapter import preprocess, render_map
from .errors import TrajMapError
from .. import sessions

FUNCTION_NAMES = {
    "preprocess",
    "validate_csv",
    "matrix2map",
    "matrix2shift",
    "shift2graph",
    "matrix_average",
    "matrix_subtract",
}


def _in_path(session_id: str, relative_path: str) -> str:
    return str(sessions.resolve_within_session(session_id, relative_path))


def _out_path(session_id: str, job_id: str, filename: str) -> str:
    return str(sessions.job_results_dir(session_id, job_id) / filename)


def run_job(function: str, params: dict, session_id: str, job_id: str) -> dict:
    """Run one job. Returns a dict with 'outputs' (paths inside results/<job_id>/)
    and, when useful, 'metadata'. Raises TrajMapError for expected failures.
    The worker stores that as status 'failed'."""
    if function not in FUNCTION_NAMES:
        raise TrajMapError(f"Unknown function: {function}")

    handler: Callable[[dict, str, str], dict] = _HANDLERS[function]
    return handler(params, session_id, job_id)


def _handle_preprocess(params: dict, session_id: str, job_id: str) -> dict:
    try:
        topology = _in_path(session_id, params["topology_path"])
        trajectory = _in_path(session_id, params["trajectory_path"])
    except KeyError as exc:
        raise TrajMapError("topology_path and trajectory_path are required.") from exc
    except ValueError as exc:
        raise TrajMapError(str(exc)) from exc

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
    return {"outputs": ["matrix.csv"], "metadata": meta}


def _handle_validate_csv(params: dict, session_id: str, job_id: str) -> dict:
    csv_path = _in_path(session_id, params["csv_path"])
    matrix = core.csv2matrix(csv_path)
    return {
        "outputs": [],
        "metadata": {"n_residues": matrix.shape[0], "n_frames": matrix.shape[1]},
    }


def _map_number(params: dict, name: str, default, caster):
    try:
        return caster(params.get(name, default))
    except (TypeError, ValueError) as exc:
        raise TrajMapError(f"{name} must be a number.") from exc


def _handle_matrix2map(params: dict, session_id: str, job_id: str) -> dict:
    try:
        csv_path = _in_path(session_id, params["csv_path"])
    except KeyError as exc:
        raise TrajMapError("csv_path is required.") from exc
    matrix = core.csv2matrix(csv_path)
    output_path = _out_path(session_id, job_id, "map.png")

    meta = render_map(
        matrix,
        output_path,
        params.get("title", ""),
        x_major=_map_number(params, "x_major", 25, int),
        x_minor=_map_number(params, "x_minor", 5, int),
        y_major=_map_number(params, "y_major", 20, int),
        y_minor=_map_number(params, "y_minor", 5, int),
        vmin=_map_number(params, "vmin", 0.0, float),
        vmax=_map_number(params, "vmax", 7.0, float),
        cmap=_map_number(params, "cmap", 0, int),
        aspect=_map_number(params, "aspect", 0, int),
    )
    return {"outputs": ["map.png"], "metadata": meta}


def _whole_number(value, label: str) -> int:
    if isinstance(value, bool):
        raise TrajMapError(f"{label} must be a whole number.")
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise TrajMapError(f"{label} must be a whole number.") from exc


def _shift_range_error(n_residues: int, n_frames: int) -> TrajMapError:
    last_frame = n_frames + 1
    return TrajMapError(
        f"This matrix has frames 2-{last_frame} and residues 1-{n_residues} "
        "(frame 1 is the empty reference)."
    )


def _handle_matrix2shift(params: dict, session_id: str, job_id: str) -> dict:
    csv_path = _in_path(session_id, params["csv_path"])
    matrix = core.csv2matrix(csv_path)
    n_residues, n_frames = matrix.shape
    # The form uses the core's numbers: residue 1 is row 0, frame 2 is column 0.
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
    output_path = _out_path(session_id, job_id, "shift.csv")
    shift_data.to_csv(output_path, index=False)
    return {"outputs": ["shift.csv"], "metadata": {"n_points": len(shift_data)}}


def _handle_shift2graph(params: dict, session_id: str, job_id: str) -> dict:
    shift_csv_path = _in_path(session_id, params["shift_csv_path"])
    shift_data = pd.read_csv(shift_csv_path)
    output_path = _out_path(session_id, job_id, "graph.png")

    meta = core.shift2graph(
        shift_data,
        output_path,
        title=params.get("title", ""),
        label=params.get("label", ""),
        y_min=float(params.get("y_min", 0.0)),
        y_max=float(params.get("y_max", 5.0)),
        y_step=float(params.get("y_step", 1.0)),
        y_tick=float(params.get("y_tick", 0.1)),
        x_min=float(params.get("x_min", 2.0)),
        x_max=float(params["x_max"]) if "x_max" in params else float(shift_data["frame"].max()),
        x_step=float(params.get("x_step", 20.0)),
        x_tick=float(params.get("x_tick", 10.0)),
        roll_avg=int(params.get("roll_avg", 10)),
        color=params.get("color", "black"),
        dpi=int(params.get("dpi", 300)),
    )
    return {"outputs": ["graph.png"], "metadata": meta}


def _handle_matrix_average(params: dict, session_id: str, job_id: str) -> dict:
    csv_paths = [_in_path(session_id, p) for p in params["csv_paths"]]
    matrices = [core.csv2matrix(p) for p in csv_paths]
    result = core.matrix_average(matrices)
    output_path = _out_path(session_id, job_id, "average.csv")
    result.to_csv(output_path, index=False)
    return {"outputs": ["average.csv"], "metadata": {"n_matrices": len(matrices)}}


def _handle_matrix_subtract(params: dict, session_id: str, job_id: str) -> dict:
    path_a = _in_path(session_id, params["csv_path_a"])
    path_b = _in_path(session_id, params["csv_path_b"])
    matrix_a = core.csv2matrix(path_a)
    matrix_b = core.csv2matrix(path_b)
    result = core.matrix_subtract(matrix_a, matrix_b)
    output_path = _out_path(session_id, job_id, "difference.csv")
    result.to_csv(output_path, index=False)
    return {"outputs": ["difference.csv"], "metadata": {}}


_HANDLERS: dict[str, Callable[[dict, str, str], dict]] = {
    "preprocess": _handle_preprocess,
    "validate_csv": _handle_validate_csv,
    "matrix2map": _handle_matrix2map,
    "matrix2shift": _handle_matrix2shift,
    "shift2graph": _handle_shift2graph,
    "matrix_average": _handle_matrix_average,
    "matrix_subtract": _handle_matrix_subtract,
}
