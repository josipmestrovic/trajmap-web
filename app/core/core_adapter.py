"""Call Matej Kožić's preprocessing function. The import is lazy so the app
and the tests start without mdtraj."""

from __future__ import annotations

import contextlib
import os
import sys
from pathlib import Path

import pandas as pd

from .errors import TrajMapError

_CORE_DIR = Path(__file__).resolve().parents[2] / "vendor" / "trajmap"
_ALLOWED_MOLECULES = frozenset({"protein", "dna"})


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
