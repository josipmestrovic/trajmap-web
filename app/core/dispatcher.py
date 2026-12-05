"""Dispatcher: turns {function, params} from the web into function calls and
resolves every path inside the session directory. This is the only module that
knows both mock_science and trajmap_core."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

import pandas as pd

from . import mock_science as science  # TODO: replace with the delivered core when it is wired in
from . import trajmap_core as core
from .errors import TrajMapError
from .. import sessions

FUNCTION_NAMES = {
    "traj2pdb",
    "pdb2csv",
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


def _handle_traj2pdb(params: dict, session_id: str, job_id: str) -> dict:
    topology = _in_path(session_id, params["topology_path"])
    trajectory = _in_path(session_id, params["trajectory_path"])
    stride = int(params.get("stride", 1))
    output_path = _out_path(session_id, job_id, "trajectory.pdb")

    meta = science.traj2pdb(topology, trajectory, stride, output_path)
    return {"outputs": ["trajectory.pdb"], "metadata": meta}


def _handle_pdb2csv(params: dict, session_id: str, job_id: str) -> dict:
    pdb_path = _in_path(session_id, params["pdb_path"])
    n_residues = int(params["n_residues"])
    output_path = _out_path(session_id, job_id, "matrix.csv")

    meta = science.pdb2csv(pdb_path, output_path, n_residues)
    return {"outputs": ["matrix.csv"], "metadata": meta}


def _handle_validate_csv(params: dict, session_id: str, job_id: str) -> dict:
    csv_path = _in_path(session_id, params["csv_path"])
    matrix = core.csv2matrix(csv_path)
    return {
        "outputs": [],
        "metadata": {"n_residues": matrix.shape[0], "n_frames": matrix.shape[1]},
    }


def _handle_matrix2map(params: dict, session_id: str, job_id: str) -> dict:
    csv_path = _in_path(session_id, params["csv_path"])
    matrix = core.csv2matrix(csv_path)
    output_path = _out_path(session_id, job_id, "map.png")

    meta = core.matrix2map(
        matrix,
        output_path,
        params.get("title", ""),
        x_major=int(params.get("x_major", 25)),
        x_minor=int(params.get("x_minor", 5)),
        y_major=int(params.get("y_major", 20)),
        y_minor=int(params.get("y_minor", 5)),
        vmin=float(params.get("vmin", 0.0)),
        vmax=float(params.get("vmax", 7.0)),
        cmap=int(params.get("cmap", 0)),
        aspect=int(params.get("aspect", 0)),
        dpi=int(params.get("dpi", 300)),
    )
    return {"outputs": ["map.png"], "metadata": meta}


def _handle_matrix2shift(params: dict, session_id: str, job_id: str) -> dict:
    csv_path = _in_path(session_id, params["csv_path"])
    matrix = core.csv2matrix(csv_path)

    shift_data = core.matrix2shift(
        matrix,
        res1=int(params["res1"]),
        res2=int(params["res2"]),
        time1=int(params["time1"]),
        time2=int(params["time2"]),
    )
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
        y_max=float(params["y_max"]) if "y_max" in params else None,
        y_step=float(params.get("y_step", 1.0)),
        y_tick=float(params.get("y_tick", 0.1)),
        x_min=float(params.get("x_min", 0.0)),
        x_max=float(params.get("x_max", 100.0)),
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
    "traj2pdb": _handle_traj2pdb,
    "pdb2csv": _handle_pdb2csv,
    "validate_csv": _handle_validate_csv,
    "matrix2map": _handle_matrix2map,
    "matrix2shift": _handle_matrix2shift,
    "shift2graph": _handle_shift2graph,
    "matrix_average": _handle_matrix_average,
    "matrix_subtract": _handle_matrix_subtract,
}
