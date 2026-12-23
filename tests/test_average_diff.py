from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from app.core.core_adapter import average, difference
from app.core.errors import TrajMapError
from app.core.trajmap_core import csv2matrix


def _frame(values, columns, index):
    return pd.DataFrame(values, columns=columns, index=index)


def _assert_frame(result, expected, columns, index):
    assert list(result.columns) == list(columns)
    assert list(result.index) == list(index)
    np.testing.assert_array_equal(result.to_numpy(), np.asarray(expected, dtype=float))


def test_average_of_a_matrix_with_itself_is_that_matrix():
    matrix = _frame([[1.0, 2.0], [3.0, 4.0]], ["a", "b"], [7, 8])
    result = average([matrix, matrix])
    _assert_frame(result, matrix.to_numpy(), matrix.columns, matrix.index)


def test_average_of_three_matrices_matches_the_hand_mean_and_keeps_nan():
    columns = ["a", "b"]
    index = [0, 1]
    first = _frame([[1.0, np.nan], [3.0, 4.0]], columns, index)
    second = _frame([[5.0, 6.0], [7.0, 8.0]], columns, index)
    third = _frame([[9.0, 0.0], [np.nan, 2.0]], columns, index)
    matrices = [first, second, third]
    expected = np.mean([matrix.to_numpy() for matrix in matrices], axis=0)
    result = average(matrices)
    _assert_frame(result, expected, columns, index)
    assert np.isnan(result.to_numpy()[0, 1])
    assert np.isnan(result.to_numpy()[1, 0])


def test_difference_of_a_matrix_with_itself_is_zero():
    matrix = _frame([[1.0, 2.0], [3.0, 4.0]], ["a", "b"], [1, 2])
    result = difference(matrix, matrix)
    _assert_frame(result, np.zeros((2, 2)), matrix.columns, matrix.index)


def test_difference_matches_the_hand_subtraction_and_keeps_nan():
    columns = ["left", "right"]
    index = ["r0", "r1"]
    matrix_a = _frame([[1.0, np.nan], [4.0, 8.0]], columns, index)
    matrix_b = _frame([[0.5, 1.0], [np.nan, 3.0]], columns, index)
    expected = matrix_a.to_numpy() - matrix_b.to_numpy()
    result = difference(matrix_a, matrix_b)
    _assert_frame(result, expected, columns, index)
    assert np.isnan(result.to_numpy()[0, 1])
    assert np.isnan(result.to_numpy()[1, 0])


def test_same_shape_with_different_column_labels_is_positional():
    matrix_a = _frame([[1.0, 2.0], [3.0, 4.0]], ["x", "y"], [10, 11])
    matrix_b = _frame([[5.0, 7.0], [9.0, 11.0]], ["p", "q"], [0, 1])
    averaged = average([matrix_a, matrix_b])
    subtracted = difference(matrix_a, matrix_b)
    _assert_frame(averaged, np.mean([matrix_a.to_numpy(), matrix_b.to_numpy()], axis=0), ["x", "y"], [10, 11])
    _assert_frame(subtracted, matrix_a.to_numpy() - matrix_b.to_numpy(), ["x", "y"], [10, 11])
    assert not averaged.isna().any().any()
    assert not subtracted.isna().any().any()


def test_average_rejects_fewer_than_two_matrices():
    matrix = _frame([[1.0]], ["a"], [0])
    with pytest.raises(TrajMapError, match="At least 2 matrices are required for an average."):
        average([])
    with pytest.raises(TrajMapError, match="At least 2 matrices are required for an average."):
        average([matrix])


def test_shape_mismatch_uses_the_current_messages():
    wide = _frame([[1.0, 2.0]], ["a", "b"], [0])
    tall = _frame([[1.0], [2.0]], ["a"], [0, 1])
    with pytest.raises(TrajMapError, match=r"Matrices do not have the same shape: \(1, 2\) vs \(2, 1\)\."):
        average([wide, tall])
    with pytest.raises(
        TrajMapError,
        match=r"A difference is not possible \(for example, simulations of different length\)\.",
    ):
        difference(wide, tall)


def test_average_names_both_sizes_when_they_differ():
    wide = pd.DataFrame(np.zeros((78, 3)))
    other = pd.DataFrame(np.zeros((40, 50)))
    with pytest.raises(TrajMapError, match=r"Matrices do not have the same shape: \(78, 3\) vs \(40, 50\)\."):
        average([wide, other])


def test_csv_round_trip_keeps_values_and_drops_the_reference_column(tmp_path):
    raw = tmp_path / "with-reference.csv"
    raw.write_text("1,2,3\n,1,5\n,3,9\n", encoding="utf-8")
    loaded = csv2matrix(str(raw))
    assert loaded.shape == (2, 2)
    assert list(loaded.columns) == ["2", "3"]
    other = loaded + 1
    result = average([loaded, other])
    expected = np.mean([loaded.to_numpy(), other.to_numpy()], axis=0)
    _assert_frame(result, expected, loaded.columns, loaded.index)

    out = tmp_path / "average.csv"
    result.to_csv(out, index=False)
    again = csv2matrix(str(out))
    assert list(again.columns) == ["2", "3"]
    np.testing.assert_array_equal(again.to_numpy(), expected)


def _point_data_at(monkeypatch, tmp_path):
    from app import config

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SESSIONS_DIR", data / "sessions")
    monkeypatch.setattr(config, "DB_PATH", data / "trajmap.db")
    return data


def _write_matrix(data, name, text, session_id="session-one"):
    uploads = data / "sessions" / session_id / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    (uploads / name).write_text(text, encoding="utf-8")
    return f"uploads/{name}"


def test_dispatcher_writes_average_and_difference_csv(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    path_a = _write_matrix(data, "a.csv", "1,2,3\n,1,4\n,2,6\n")
    path_b = _write_matrix(data, "b.csv", "1,2,3\n,3,8\n,4,10\n")
    session_id = "session-one"

    averaged = dispatcher.run_job(
        "matrix_average",
        {"csv_paths": [path_a, path_b]},
        session_id,
        "job-average",
    )
    subtracted = dispatcher.run_job(
        "matrix_subtract",
        {"csv_path_a": path_a, "csv_path_b": path_b},
        session_id,
        "job-difference",
    )

    assert averaged["outputs"] == ["average.csv"]
    assert averaged["metadata"]["n_matrices"] == 2
    assert averaged["metadata"]["n_residues"] == 2
    assert averaged["metadata"]["n_frames"] == 2
    assert subtracted["outputs"] == ["difference.csv"]

    results = data / "sessions" / session_id / "results"
    average_csv = csv2matrix(str(results / "job-average" / "average.csv"))
    difference_csv = csv2matrix(str(results / "job-difference" / "difference.csv"))
    assert list(average_csv.columns) == ["2", "3"]
    assert list(difference_csv.columns) == ["2", "3"]
    np.testing.assert_array_equal(average_csv.to_numpy(), np.array([[2.0, 6.0], [3.0, 8.0]]))
    np.testing.assert_array_equal(difference_csv.to_numpy(), np.array([[-2.0, -4.0], [-2.0, -4.0]]))
    assert Path(results / "job-average" / "average.csv").read_text(encoding="utf-8").splitlines()[0] == "2,3"
