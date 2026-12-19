"""The committed sample catalog. Serving the files arrives in later commits."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "app" / "sample_data"

DNA = (
    "avg1A.csv",
    "avg2A.csv",
    "avg3A.csv",
    "avg1B.csv",
    "avg2B.csv",
    "avg3B.csv",
    "avg_30223.csv",
    "avg_30671.csv",
)


def test_catalog_matrices_load_at_the_expected_shapes():
    from app.csv_info import detect
    from app.core.trajmap_core import csv2matrix

    protein = detect(SAMPLE / "protein_matrix.csv")
    assert protein == {"n_residues": 60, "n_frames": 50}
    assert tuple(csv2matrix(str(SAMPLE / "protein_matrix.csv")).shape) == (60, 50)
    shapes = set()
    for name in DNA:
        path = SAMPLE / "matrices" / name
        dims = detect(path)
        assert dims == {"n_residues": 40, "n_frames": 250}
        shapes.add(tuple(csv2matrix(str(path)).shape))
    assert shapes == {(40, 250)}
    assert (SAMPLE / "test_protein.pdb").is_file()
