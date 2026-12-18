"""CSV shape for an uploaded matrix.

csv.reader counts fields first, including commas inside quotes. pandas
read_csv drops extra trailing fields, so a ragged row has to be rejected
here. An all-NaN first column is the empty reference and is dropped by
csv2matrix, so the frame count is the width after that drop. A numeric
first column keeps every column.
"""

from __future__ import annotations

import csv
import json
import os
from pathlib import Path

from . import config
from .core.errors import TrajMapError
from .core.trajmap_core import csv2matrix

_RAGGED = "The CSV rows do not all have the same number of columns."


def detect(path: Path) -> dict[str, int]:
    """Residues and frames after the same checks the worker will run."""
    try:
        _reject_ragged(path)
        matrix = csv2matrix(str(path))
    except UnicodeDecodeError as exc:
        raise TrajMapError("The CSV file could not be read.") from exc
    rows, cols = (int(matrix.shape[0]), int(matrix.shape[1]))
    limit = config.MATRIX_MAX_DIM
    if rows > limit or cols > limit:
        raise TrajMapError(
            f"Matrix is too large ({rows}x{cols}). The limit is {limit}x{limit}."
        )
    return {"n_residues": rows, "n_frames": cols}


def _reject_ragged(path: Path) -> None:
    """Header width is the rule. An empty file is left for csv2matrix."""
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.reader(handle)
        try:
            header = next(reader)
        except StopIteration:
            return
        width = len(header)
        for row in reader:
            if len(row) != width:
                raise TrajMapError(_RAGGED)


def write_sidecar(dest: Path, payload: dict) -> None:
    """Replace dest's .meta.json via a temp file in the same directory.

    A failure removes the temp file. The caller deletes the upload.
    """
    sidecar = dest.with_name(dest.name + ".meta.json")
    temporary = dest.with_name(dest.name + ".meta.json.part")
    text = json.dumps(payload) + "\n"
    try:
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, sidecar)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
