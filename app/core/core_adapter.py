"""Call Matej Kožić's preprocessing, map, average, and difference functions.
The import is lazy so the app and the tests start without mdtraj."""

from __future__ import annotations

import contextlib
import math
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from .. import config
from .errors import TrajMapError

_CORE_DIR = Path(__file__).resolve().parents[2] / "vendor" / "trajmap"
_ALLOWED_MOLECULES = frozenset({"protein", "dna"})
# Same queries as TM_CORE.traj2pdb2csv.
_PROTEIN_SELECTION = "backbone"
_DNA_SELECTION = "resname DT or resname DC or resname DA or resname DG"


def _read_topology(topology_path: Path):
    """Topology for the molecule check, without every frame of the file.

    load_topology reads one PDB frame, a .gro structure, and AMBER
    .prmtop/.parm7/.prm7. A format it rejects is opened with md.load, so a
    file md.load can open is still checked.
    """
    import mdtraj as md

    try:
        return md.load_topology(str(topology_path))
    except OSError:
        return md.load(str(topology_path)).topology


def _require_selected_atoms(topology_path: Path, molecule_name: str) -> None:
    """Fail before the core when the molecule type matches no atoms.

    The core slices with these queries and then calls superpose. An empty
    slice surfaces as an overflow message, so the check happens here.
    """
    try:
        topology = _read_topology(topology_path)
    except (OSError, ValueError, IndexError, AttributeError):
        # A stub or a file the core will reject itself. A real structure
        # loads, and only then is an empty selection our error.
        return
    if molecule_name == "protein":
        selected = topology.select(_PROTEIN_SELECTION)
        if len(selected) == 0:
            raise TrajMapError("The file has no protein atoms. Check the molecule type.")
    else:
        selected = topology.select(_DNA_SELECTION)
        if len(selected) == 0:
            raise TrajMapError("The file has no DNA atoms. Check the molecule type.")


def _load_core():
    import matplotlib

    matplotlib.use("Agg")
    core_dir = str(_CORE_DIR)
    if core_dir not in sys.path:
        sys.path.insert(0, core_dir)
    import TM_CORE

    return TM_CORE


def preprocess(topology, trajectory, stride, molecule, out_csv, workdir) -> dict:
    """Run traj2pdb2csv and report the size of the CSV it wrote.

    Paths are made absolute before the working directory changes, because the
    core always writes ./traj2pdb_output.pdb in whatever directory is current.
    The worker runs this in a child process, so the change of directory does
    not move the worker's own current directory. An empty protein or DNA
    selection is rejected first, with a message about the molecule type,
    instead of the core's superpose error.
    """
    if isinstance(stride, bool) or not isinstance(stride, int) or stride < 1:
        raise TrajMapError("stride must be an integer greater than or equal to 1.")
    if not isinstance(molecule, str) or molecule.lower() not in _ALLOWED_MOLECULES:
        raise TrajMapError("molecule must be protein or DNA.")
    molecule_name = molecule.lower()

    topology_path = Path(topology).resolve()
    trajectory_path = Path(trajectory).resolve()
    out_csv_path = Path(out_csv).resolve()
    workdir_path = Path(workdir).resolve()

    if not topology_path.is_file() or not trajectory_path.is_file():
        raise TrajMapError("Could not read the trajectory or topology file.")

    _require_selected_atoms(topology_path, molecule_name)

    workdir_path.mkdir(parents=True, exist_ok=True)
    out_csv_path.parent.mkdir(parents=True, exist_ok=True)

    core = _load_core()
    previous = Path.cwd()
    try:
        os.chdir(workdir_path)
        try:
            with open(os.devnull, "w", encoding="utf-8") as sink, contextlib.redirect_stdout(sink):
                core.traj2pdb2csv(
                    str(topology_path),
                    str(trajectory_path),
                    stride,
                    molecule_name,
                    str(out_csv_path),
                )
        except (ValueError, OSError, KeyError, IndexError, OverflowError) as exc:
            message = str(exc).strip()
            if isinstance(exc, OSError) or not message:
                message = "Could not read the trajectory or topology file."
            raise TrajMapError(message) from exc
    finally:
        os.chdir(previous)

    if not out_csv_path.is_file():
        raise TrajMapError("Could not read the trajectory or topology file.")

    matrix = pd.read_csv(out_csv_path)
    if matrix.shape[0] == 0 or matrix.shape[1] == 0:
        raise TrajMapError("Could not read the trajectory or topology file.")

    n_frames = int(matrix.shape[1])
    if matrix.iloc[:, 0].isna().all():
        n_frames -= 1

    return {
        "n_residues": int(matrix.shape[0]),
        "n_frames": n_frames,
        "molecule": molecule_name,
    }


def _whole_number(value, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TrajMapError(f"{label} must be a whole number.")
    return value


def render_map(
    matrix,
    out_png,
    title,
    *,
    x_major,
    x_minor,
    y_major,
    y_minor,
    vmin,
    vmax,
    cmap,
    aspect,
) -> dict:
    """Draw a trajectory map with TM_CORE.matrix2map.

    csv2matrix has already dropped the empty reference frame. This puts that
    column back so the core's own axis numbers stay in place. The core then
    pads one extra row and column, which is the black edge on the left and
    the bottom. Tick spacing is chosen by the dispatcher from the matrix
    size unless the request sets it. Colormap codes are the core's 0-4.
    Seismic maps (1 and 3) need vmin = -vmax, because the core does not make
    that range symmetric.
    """
    for value, label in (
        (x_major, "x_major"),
        (x_minor, "x_minor"),
        (y_major, "y_major"),
        (y_minor, "y_minor"),
    ):
        if _whole_number(value, label) <= 0:
            raise TrajMapError(f"{label} must be greater than 0.")
    if not isinstance(vmin, (int, float)) or isinstance(vmin, bool):
        raise TrajMapError("vmin must be a number.")
    if not isinstance(vmax, (int, float)) or isinstance(vmax, bool):
        raise TrajMapError("vmax must be a number.")
    if isinstance(cmap, bool) or not isinstance(cmap, int) or cmap not in config.ALLOWED_CMAP_CODES:
        raise TrajMapError("cmap must be a whole number from 0 to 4.")
    cmap_code = cmap
    vmin_value = float(vmin)
    vmax_value = float(vmax)
    if cmap_code in (1, 3):
        if not (vmax_value > 0 and math.isclose(vmin_value, -vmax_value, rel_tol=0, abs_tol=1e-9)):
            raise TrajMapError("vmin and vmax must be symmetric around zero for a seismic map.")
    elif vmin_value >= vmax_value:
        raise TrajMapError("vmin must be less than vmax.")
    aspect_code = _whole_number(aspect, "aspect")
    if aspect_code not in (0, 1):
        raise TrajMapError("aspect must be 0 (auto) or 1 (square pixels).")

    values = np.asarray(matrix, dtype=float)
    if values.ndim != 2 or values.shape[0] == 0 or values.shape[1] == 0:
        raise TrajMapError("The CSV matrix has no data.")
    n_residues, n_frames = values.shape
    reference = np.full((n_residues, 1), np.nan)
    drawing = np.hstack((reference, values))
    params = [
        x_major,
        x_minor,
        y_major,
        y_minor,
        vmin_value,
        vmax_value,
        int(n_residues),
        cmap_code,
        aspect_code,
    ]

    out_png_path = Path(out_png).resolve()
    core = _load_core()
    import matplotlib.pyplot as plt

    plt.close("all")
    try:
        try:
            with open(os.devnull, "w", encoding="utf-8") as sink, contextlib.redirect_stdout(sink):
                core.matrix2map(drawing, str(out_png_path), "" if title is None else str(title), params)
        except (ValueError, TypeError, ZeroDivisionError, OSError, KeyError) as exc:
            message = str(exc).strip() or "Could not draw the trajectory map."
            if isinstance(exc, OSError):
                message = "Could not draw the trajectory map."
            raise TrajMapError(message) from exc
    finally:
        plt.close("all")

    if not out_png_path.is_file():
        raise TrajMapError("Could not draw the trajectory map.")

    return {"n_residues": int(n_residues), "n_frames": int(n_frames)}


def _same_shape(left: pd.DataFrame, right: pd.DataFrame, *, difference: bool) -> None:
    if left.shape == right.shape:
        return
    message = f"Matrices do not have the same shape: {left.shape} vs {right.shape}."
    if difference:
        message += (
            " A difference is not possible (for example, simulations of different length)."
        )
    raise TrajMapError(message)


def _frame_from(values, template: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame(np.asarray(values), index=template.index, columns=template.columns)


def average(matrices) -> pd.DataFrame:
    """Element-wise mean of two or more matrices, by position.

    Values go to TM_CORE.matrix_average as plain arrays, so column labels are
    not aligned. The result keeps the columns and index of the first matrix.
    NaN stays NaN.
    """
    if len(matrices) < 2:
        raise TrajMapError("At least 2 matrices are required for an average.")
    first = matrices[0]
    for matrix in matrices[1:]:
        _same_shape(first, matrix, difference=False)

    core = _load_core()
    try:
        with open(os.devnull, "w", encoding="utf-8") as sink, contextlib.redirect_stdout(sink):
            values = core.matrix_average(*[matrix.to_numpy() for matrix in matrices])
    except ValueError as exc:
        message = str(exc).strip() or "Could not average the matrices."
        raise TrajMapError(message) from exc
    return _frame_from(values, first)


def difference(matrix_a: pd.DataFrame, matrix_b: pd.DataFrame) -> pd.DataFrame:
    """Element-wise difference A - B, by position.

    Values go to TM_CORE.matrix_diff as plain arrays, so column labels are
    not aligned. The result keeps the columns and index of A. NaN stays NaN.
    """
    _same_shape(matrix_a, matrix_b, difference=True)
    core = _load_core()
    try:
        with open(os.devnull, "w", encoding="utf-8") as sink, contextlib.redirect_stdout(sink):
            values = core.matrix_diff(matrix_a.to_numpy(), matrix_b.to_numpy())
    except ValueError as exc:
        message = str(exc).strip() or "Could not subtract the matrices."
        raise TrajMapError(message) from exc
    return _frame_from(values, matrix_a)
