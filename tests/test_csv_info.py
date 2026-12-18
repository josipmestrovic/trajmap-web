"""CSV inspection: ragged rows, the dropped reference column, and the size cap."""

from pathlib import Path

import pytest

from app.core.errors import TrajMapError
from app.csv_info import detect


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "matrix.csv"
    path.write_text(text, encoding="utf-8")
    return path


def test_a_numeric_first_column_keeps_every_column(tmp_path):
    found = detect(_write(tmp_path, "0,1\n1,2\n3,4\n"))
    assert found == {"n_residues": 2, "n_frames": 2}


def test_an_all_nan_first_column_is_not_a_frame(tmp_path):
    found = detect(_write(tmp_path, "ref,f2,f3\n,1,2\n,3,4\n"))
    assert found == {"n_residues": 2, "n_frames": 2}


def test_a_quoted_comma_is_one_column(tmp_path):
    found = detect(_write(tmp_path, '"a,b",c\n1,2\n'))
    assert found == {"n_residues": 1, "n_frames": 2}


def test_a_ragged_row_is_rejected(tmp_path):
    with pytest.raises(TrajMapError, match="^The CSV rows do not all have the same number of columns.$"):
        detect(_write(tmp_path, "a,b\n1,2,3\n"))


def test_the_sample_matrix_is_60_by_100():
    sample = Path(__file__).resolve().parents[1] / "app" / "sample_data" / "sample_matrix.csv"
    assert detect(sample) == {"n_residues": 60, "n_frames": 100}


def test_a_shape_over_the_configured_limit_is_rejected(monkeypatch, tmp_path):
    from app import config

    monkeypatch.setattr(config, "MATRIX_MAX_DIM", 1)
    with pytest.raises(TrajMapError, match=r"^Matrix is too large \(2x2\)\. The limit is 1x1\.$"):
        detect(_write(tmp_path, "0,1\n1,2\n3,4\n"))
