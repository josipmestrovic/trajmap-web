"""Local matrix and plot functions.

Preprocessing goes through app/core/core_adapter.py into
vendor/trajmap/TM_CORE.traj2pdb2csv. The trajectory map goes through the same
adapter into TM_CORE.matrix2map. This module still draws the shift graph, the
average, and the difference.
"""

from __future__ import annotations

import logging
import math
from typing import Sequence

import matplotlib

matplotlib.use("Agg")  # before pyplot is imported, so drawing does not need a display

import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.ticker import MultipleLocator

from .errors import TrajMapError

logger = logging.getLogger("trajmap")


# ---------------------------------------------------------------------------
# csv2matrix
# ---------------------------------------------------------------------------

def csv2matrix(csv_path: str) -> pd.DataFrame:
    """Load and check a CSV matrix (residue x frame)."""
    try:
        matrix = pd.read_csv(csv_path, index_col=None)
    except FileNotFoundError as exc:
        raise TrajMapError(f"File not found: {csv_path}") from exc
    except pd.errors.EmptyDataError as exc:
        raise TrajMapError("The CSV file is empty.") from exc

    if matrix.shape[0] == 0 or matrix.shape[1] == 0:
        raise TrajMapError("The CSV matrix has no data.")

    non_numeric = matrix.select_dtypes(exclude=["number"]).columns.tolist()
    if non_numeric:
        raise TrajMapError(
            f"The CSV has non-numeric values in columns: {non_numeric}"
        )

    # Matej's reference frame 1 is dropped on read. render_map puts that column
    # back before TM_CORE draws, so the picture still counts from his numbers.
    # Inside this module, row 0 is residue 1 and column 0 is frame 2.
    if matrix.iloc[:, 0].isna().all():
        matrix = matrix.iloc[:, 1:]
        if matrix.shape[0] == 0 or matrix.shape[1] == 0:
            raise TrajMapError("The CSV matrix has no data.")

    if matrix.isna().any().any():
        raise TrajMapError("The CSV contains empty (NaN) values.")

    if matrix.shape[0] > 10_000 or matrix.shape[1] > 10_000:
        raise TrajMapError(
            f"Matrix is too large ({matrix.shape[0]}x{matrix.shape[1]}). The limit is 10000x10000."
        )

    return matrix


# ---------------------------------------------------------------------------
# matrix2shift
# ---------------------------------------------------------------------------

def matrix2shift(
    matrix: pd.DataFrame, res1: int, res2: int, time1: int, time2: int
) -> pd.DataFrame:
    """Time series for one residue, or the mean of a region.

    Proposal, still to be confirmed: res2 and time2 are inclusive,
    matching the tool's written description.
    """
    n_residues, n_frames = matrix.shape
    if not (0 <= res1 <= res2 < n_residues):
        raise TrajMapError(
            f"Invalid residue range [{res1}, {res2}] for a matrix with {n_residues} residues."
        )
    if not (0 <= time1 <= time2 < n_frames):
        raise TrajMapError(
            f"Invalid frame range [{time1}, {time2}] for a matrix with {n_frames} frames."
        )

    arr = np.array(matrix)
    if res1 == res2:
        series = arr[res1, time1 : time2 + 1]
    else:
        region = arr[res1 : res2 + 1, time1 : time2 + 1]
        series = region.mean(axis=0)

    return pd.DataFrame({"frame": np.arange(time1, time2 + 1), "shift": series})


# ---------------------------------------------------------------------------
# shift2graph
# ---------------------------------------------------------------------------

def shift2graph(
    shift_data: pd.DataFrame,
    output_path: str,
    title: str,
    label: str,
    *,
    y_min: float = 0.0,
    y_max: float | None = None,
    y_step: float = 1.0,
    y_tick: float = 0.1,
    x_min: float = 0.0,
    x_max: float = 100.0,
    x_step: float = 20.0,
    x_tick: float = 10.0,
    roll_avg: int = 10,
    color: str = "black",
    dpi: int = 300,
) -> dict:
    """Draw a shift graph. The y axis fits the data unless y_max is set.
    The x axis runs from x_min to x_max. One point is a marker, and its tick
    is drawn only when that frame lies inside the x limits."""
    from .. import config  # local import to avoid a cycle when the package loads

    if color not in config.ALLOWED_GRAPH_COLORS:
        raise TrajMapError(
            f"Color '{color}' is not allowed. Allowed: {sorted(config.ALLOWED_GRAPH_COLORS)}"
        )
    single_point = len(shift_data) == 1
    if not single_point and (roll_avg < 1 or roll_avg >= len(shift_data)):
        raise TrajMapError(
            f"roll_avg must be between 1 and {len(shift_data) - 1} (points: {len(shift_data)})."
        )
    if y_step <= 0 or x_step <= 0:
        raise TrajMapError("y_step and x_step must be positive.")
    if x_min >= x_max:
        raise TrajMapError("x_min must be less than x_max.")

    values = shift_data["shift"].astype("float64")
    rolling = None if single_point else values.rolling(roll_avg).mean()
    finite = values.to_numpy()
    finite = finite[np.isfinite(finite)]
    if rolling is not None:
        rolled = rolling.to_numpy()
        finite = np.concatenate((finite, rolled[np.isfinite(rolled)]))
    if finite.size == 0:
        raise TrajMapError("No finite shift values to plot.")

    if y_max is None:
        data_max = float(np.max(finite))
        target = data_max + 0.05 * (data_max - y_min)
        steps = math.ceil((target - y_min) / y_step - 1e-12)
        if steps < 1:
            steps = 1
        y_max = y_min + steps * y_step
    if y_min >= y_max:
        raise TrajMapError("y_min must be less than y_max.")

    fig, ax = plt.subplots()
    try:
        if single_point:
            ax.plot(
                shift_data["frame"],
                values,
                linestyle="None",
                marker="o",
                markersize=5,
                color=color,
                label=label,
            )
        else:
            ax.plot(shift_data["frame"], values, linewidth=0.3, color=color, label=label)
            ax.plot(
                shift_data["frame"],
                rolling,
                linewidth=1,
                color=color,
                label="rolling average",
            )
        ax.legend(loc="upper left", fancybox=True, shadow=True, prop={"size": 7.5})
        ax.set_ylim(y_min, y_max)  # proposal: y_max does set the top of the axis
        frame = float(shift_data["frame"].iloc[0])
        if single_point and x_min <= frame <= x_max:
            ax.set_xticks([frame])
        else:
            ax.set_xticks(np.arange(x_min, x_max + 1e-9, step=x_step))
        ax.set_yticks(np.arange(y_min, y_max + 1e-9, step=y_step))
        ax.yaxis.set_minor_locator(MultipleLocator(y_tick))
        ax.xaxis.set_minor_locator(MultipleLocator(x_tick))
        ax.set_title(title)
        ax.set_xlabel("Frame")
        ax.set_ylabel("Shift / Å")
        ax.set_xlim(x_min, x_max)
        fig.savefig(output_path, dpi=dpi)
    finally:
        plt.close(fig)

    return {"output_path": output_path}


# ---------------------------------------------------------------------------
# matrix_average / matrix_subtract
# ---------------------------------------------------------------------------

def matrix_average(matrices: Sequence[pd.DataFrame]) -> pd.DataFrame:
    """Average of two or more matrices of the same shape."""
    if len(matrices) < 2:
        raise TrajMapError("At least 2 matrices are required for an average.")
    shape = matrices[0].shape
    for m in matrices[1:]:
        if m.shape != shape:
            raise TrajMapError(
                f"Matrices do not have the same shape: {shape} vs {m.shape}."
            )
    total = matrices[0].copy()
    for m in matrices[1:]:
        total = total + m.values
    return total / len(matrices)


def matrix_subtract(matrix_a: pd.DataFrame, matrix_b: pd.DataFrame) -> pd.DataFrame:
    """Difference A - B. Both matrices must have the same shape."""
    if matrix_a.shape != matrix_b.shape:
        raise TrajMapError(
            f"Matrices do not have the same shape: {matrix_a.shape} vs {matrix_b.shape}. "
            "A difference is not possible (for example, simulations of different length)."
        )
    return matrix_a - matrix_b
