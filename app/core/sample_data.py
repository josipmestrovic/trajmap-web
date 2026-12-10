"""The bundled demo matrix for the "Try sample data" button.

The file ships with the app. data/ is only for files created at runtime,
so a fresh checkout still has a sample.
"""

from __future__ import annotations

from pathlib import Path

SAMPLE_FILENAME = "sample_matrix.csv"


def get_sample_csv_path() -> str:
    """Path to the tracked sample CSV. Raises if the checkout is incomplete."""
    path = Path(__file__).resolve().parent.parent / "sample_data" / SAMPLE_FILENAME
    if not path.is_file():
        raise FileNotFoundError(f"The sample matrix is not in the installation: {path.name}")
    return str(path)
