"""Local matrix and plot functions. traj2pdb and pdb2csv are intentionally
absent: they need mdtraj and the original PDB parser, and live as temporary
stand-ins in app/core/mock_science.py."""

from __future__ import annotations

import logging
from typing import Sequence

import matplotlib

matplotlib.use("Agg")  # before pyplot is imported, so drawing does not need a display

import matplotlib.colors as mcolors
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.ticker import AutoMinorLocator, MaxNLocator, MultipleLocator

from .errors import TrajMapError

logger = logging.getLogger("trajmap")


# ---------------------------------------------------------------------------
# Colormaps. turbo (6) and the joke map (666) are left out.
# ---------------------------------------------------------------------------

def _build_capped(base_name: str, low_color: str, high_color: str):
    base = matplotlib.colormaps[base_name].resampled(256)
    colors = base(np.linspace(0, 1, 256))
    colors[250:] = mcolors.to_rgba(high_color)
    colors[:5] = mcolors.to_rgba(low_color)
    return mcolors.LinearSegmentedColormap.from_list(f"{base_name}_capped", colors)


_CMAP_REGISTRY = {
    0: "magma",
    1: "seismic",
    2: _build_capped("viridis", "blue", "red"),
    3: _build_capped("seismic", "cyan", "fuchsia"),
    4: matplotlib.colormaps["viridis"].resampled(8),
    5: "Greys",
}


def _resolve_cmap(cmap_code: int):
    if cmap_code not in _CMAP_REGISTRY:
        raise TrajMapError(
            f"Unknown or disallowed cmap code: {cmap_code}. Allowed: 0-5."
        )
    return _CMAP_REGISTRY[cmap_code]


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

    if matrix.isna().any().any():
        raise TrajMapError("The CSV contains empty (NaN) values.")

    if matrix.shape[0] > 10_000 or matrix.shape[1] > 10_000:
        raise TrajMapError(
            f"Matrix is too large ({matrix.shape[0]}x{matrix.shape[1]}). The limit is 10000x10000."
        )

    return matrix


# ---------------------------------------------------------------------------
# matrix2map
# ---------------------------------------------------------------------------

def matrix2map(
    matrix: pd.DataFrame,
    output_path: str,
    title: str,
    *,
    x_major: int = 25,
    x_minor: int = 5,
    y_major: int = 20,
    y_minor: int = 5,
    vmin: float = 0.0,
    vmax: float = 7.0,
    cmap: int = 0,
    aspect: int = 0,
    dpi: int = 300,
) -> dict:
    """Draw a trajectory map (displacement heatmap) and save the image."""
    if x_major <= 0 or y_major <= 0:
        raise TrajMapError("x_major and y_major must be positive numbers.")
    if vmin >= vmax:
        raise TrajMapError("vmin must be less than vmax.")
    if aspect not in (0, 1):
        raise TrajMapError("aspect must be 0 (auto) or 1 (square pixels).")

    resolved_cmap = _resolve_cmap(cmap)
    n_residues, n_frames = matrix.shape

    fig, ax = plt.subplots()
    try:
        arr = np.array(matrix)
        ax.imshow(
            arr,
            cmap=resolved_cmap,
            vmin=vmin,
            vmax=vmax,
            aspect=("auto" if aspect == 0 else "equal"),
        )
        ax.invert_yaxis()
        ax.set_title(f"TrajMap {title}")
        ax.set_xticks(np.arange(0, n_frames + 1, step=x_major))
        ax.set_yticks(np.arange(0, n_residues, step=y_major))
        ax.yaxis.set_minor_locator(MultipleLocator(y_minor))
        ax.xaxis.set_minor_locator(MultipleLocator(x_minor))
        ax.set_ylabel("Residue")
        ax.set_xlabel("Frame")
        fig.colorbar(ax.images[0], ax=ax, label="Shift / Å", fraction=0.029, pad=0.028)
        fig.savefig(output_path, dpi=dpi, bbox_inches="tight")
    finally:
        plt.close(fig)

    return {"output_path": output_path, "n_residues": n_residues, "n_frames": n_frames}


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
    """Draw a shift graph (raw series plus a rolling average).

    An omitted upper limit starts at 5 Å and expands to fit larger shifts.
    An explicitly supplied upper limit remains fixed.
    """
    from .. import config  # local import to avoid a cycle when the package loads

    if color not in config.ALLOWED_GRAPH_COLORS:
        raise TrajMapError(
            f"Color '{color}' is not allowed. Allowed: {sorted(config.ALLOWED_GRAPH_COLORS)}"
        )
    if roll_avg < 1 or roll_avg >= len(shift_data):
        raise TrajMapError(
            f"roll_avg must be between 1 and {len(shift_data) - 1} (points: {len(shift_data)})."
        )
    if y_step <= 0 or x_step <= 0:
        raise TrajMapError("y_step and x_step must be positive.")
    auto_y_max = y_max is None
    if y_max is None:
        y_max = 5.0
    if y_min >= y_max:
        raise TrajMapError("y_min must be less than y_max.")

    values = shift_data["shift"].astype("float64")
    rolling = values.rolling(roll_avg).mean()
    expanded_ticks = None
    if auto_y_max:
        # A rolling mean cannot exceed the largest finite raw shift.
        finite = values[np.isfinite(values)]
        if not finite.empty and finite.max() > y_max:
            peak = float(finite.max())
            span = peak - y_min
            padded_top = peak + max(y_step / 2, span * 0.1)
            if (padded_top - y_min) / y_step > 100:
                # Keep the number of tick artists bounded for large ranges.
                ticks = MaxNLocator(nbins=10).tick_values(y_min, padded_top)
                expanded_ticks = ticks[ticks >= y_min]
            else:
                steps = int(np.ceil((padded_top - y_min) / y_step))
                expanded_ticks = y_min + np.arange(steps + 1) * y_step
            y_max = float(expanded_ticks[-1])

    fig, ax = plt.subplots()
    try:
        ax.plot(shift_data["frame"], values, linewidth=0.3, color=color, label=label)
        ax.plot(shift_data["frame"], rolling, linewidth=1, color=color, label="Rolling average")
        ax.legend(loc="upper left", fancybox=True, shadow=True, prop={"size": 7.5})
        ax.set_xlim(x_min, x_max)
        ax.set_ylim(y_min, y_max)
        ax.set_xticks(np.arange(x_min, x_max + x_step, step=x_step))
        if expanded_ticks is None:
            ax.set_yticks(np.arange(y_min, y_max, step=y_step))
        else:
            ax.set_yticks(expanded_ticks)
        if expanded_ticks is not None and 0 < y_tick < (y_max - y_min) / 100:
            ax.yaxis.set_minor_locator(AutoMinorLocator())
        else:
            ax.yaxis.set_minor_locator(MultipleLocator(y_tick))
        ax.xaxis.set_minor_locator(MultipleLocator(x_tick))
        ax.set_title(title)
        ax.set_xlabel("Frame")
        ax.set_ylabel("Shift / Å")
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
