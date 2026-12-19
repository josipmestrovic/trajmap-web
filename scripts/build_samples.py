"""Build the committed sample catalog from the original trajectory files.

The source directory is passed with --source. This script does not assume
where those files live. Preprocessing runs in a temporary directory because
the core writes traj2pdb_output.pdb in the current working directory.
Catalog files are written with LF line endings so the published size and
hash stay the same on every platform.

    python scripts/build_samples.py matrices --source <trajectory-folder>
    python scripts/build_samples.py verify
    python scripts/build_samples.py zip
    python scripts/build_samples.py zip --data-dir <data-folder>
    python scripts/build_samples.py examples
    python scripts/build_samples.py examples --data-dir <data-folder>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SAMPLE_DIR = ROOT / "app" / "sample_data"
MATRIX_DIR = SAMPLE_DIR / "matrices"

DNA_RUNS = (
    ("avg1A", "op_30223_MD_output/op_30223_m0_npt.gro", "op_30223_MD_output/op_30223_m0.xtc"),
    ("avg2A", "op_30223_MD_output/op_30223_m1_npt.gro", "op_30223_MD_output/op_30223_m1.xtc"),
    ("avg3A", "op_30223_MD_output/op_30223_m2_npt.gro", "op_30223_MD_output/op_30223_m2.xtc"),
    ("avg1B", "op_30671_MD_output/op_30671_m0_npt.gro", "op_30671_MD_output/op_30671_m0.xtc"),
    ("avg2B", "op_30671_MD_output/op_30671_m1_npt.gro", "op_30671_MD_output/op_30671_m1.xtc"),
    ("avg3B", "op_30671_MD_output/op_30671_m2_npt.gro", "op_30671_MD_output/op_30671_m2.xtc"),
)

CATALOG_MATRICES = (
    SAMPLE_DIR / "protein_matrix.csv",
    *(MATRIX_DIR / f"{name}.csv" for name, _topology, _trajectory in DNA_RUNS),
    MATRIX_DIR / "avg_30223.csv",
    MATRIX_DIR / "avg_30671.csv",
)


def _keep_lf(path: Path) -> None:
    """Store catalog text with LF so the published size and hash stay stable."""
    data = path.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    path.write_bytes(data)


def _require_source(source: Path, relative: str) -> Path:
    path = source / relative
    if not path.is_file():
        raise SystemExit(f"Missing source file: {path}")
    return path


def _preprocess(topology: Path, trajectory: Path, stride: int, molecule: str, out_csv: Path) -> None:
    from app.core.core_adapter import preprocess

    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as work:
        preprocess(topology, trajectory, stride, molecule, out_csv, work)


def build_matrices(source: Path) -> None:
    protein = _require_source(source, "test_data/test_protein.pdb")
    SAMPLE_DIR.mkdir(parents=True, exist_ok=True)
    target_pdb = SAMPLE_DIR / "test_protein.pdb"
    target_pdb.write_bytes(protein.read_bytes())
    _keep_lf(target_pdb)
    protein_csv = SAMPLE_DIR / "protein_matrix.csv"
    _preprocess(target_pdb, target_pdb, 1, "protein", protein_csv)
    _keep_lf(protein_csv)
    for name, topology, trajectory in DNA_RUNS:
        out_csv = MATRIX_DIR / f"{name}.csv"
        _preprocess(
            _require_source(source, "test_data/" + topology),
            _require_source(source, "test_data/" + trajectory),
            2,
            "dna",
            out_csv,
        )
        _keep_lf(out_csv)
    from app.core.core_adapter import average
    from app.core.trajmap_core import csv2matrix

    for label, names in (("avg_30223", ("avg1A", "avg2A", "avg3A")), ("avg_30671", ("avg1B", "avg2B", "avg3B"))):
        frames = [csv2matrix(str(MATRIX_DIR / f"{name}.csv")) for name in names]
        out_csv = MATRIX_DIR / f"{label}.csv"
        average(frames).to_csv(out_csv, index=False)
        _keep_lf(out_csv)


def verify() -> None:
    from app.csv_info import detect

    shapes = {}
    print("file\tbytes\tresidues\tframes\tsha256")
    for path in CATALOG_MATRICES:
        if not path.is_file():
            raise SystemExit(f"Missing catalog matrix: {path}")
        dims = detect(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        print(f"{path.name}\t{path.stat().st_size}\t{dims['n_residues']}\t{dims['n_frames']}\t{digest}")
        shapes[path.name] = (dims["n_residues"], dims["n_frames"])
    dna = [shapes[name] for name in shapes if name != "protein_matrix.csv"]
    if len(set(dna)) != 1 or dna[0] != (40, 250):
        raise SystemExit("DNA matrices and averages must all be 40 x 250.")
    if shapes["protein_matrix.csv"] != (60, 50):
        raise SystemExit("protein_matrix.csv must be 60 x 50.")
    pdb = SAMPLE_DIR / "test_protein.pdb"
    if not pdb.is_file():
        raise SystemExit(f"Missing catalog file: {pdb}")
    print(f"{pdb.name}\t{pdb.stat().st_size}\t-\t-\t{hashlib.sha256(pdb.read_bytes()).hexdigest()}")


def _manifest_entries() -> list[dict]:
    manifest = SAMPLE_DIR / "manifest.json"
    if not manifest.is_file():
        raise SystemExit("Missing app/sample_data/manifest.json")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    entries = data.get("files")
    if not isinstance(entries, list) or not entries:
        raise SystemExit("manifest.json has no files.")
    return entries


def build_zip(data_dir: Path) -> Path:
    """Write data/samples/trajmap-sample-data.zip with POSIX member names."""
    entries = _manifest_entries()
    folder = data_dir / "samples"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "trajmap-sample-data.zip"
    fd, tmp_name = tempfile.mkstemp(prefix="trajmap-sample-", suffix=".zip", dir=folder)
    os.close(fd)
    tmp_path = Path(tmp_name)
    replaced = False
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for entry in entries:
                relative = entry["rel_path"]
                if not isinstance(relative, str) or relative.startswith("/") or ".." in Path(relative).parts:
                    raise SystemExit(f"Bad manifest path: {relative}")
                source = (SAMPLE_DIR / relative).resolve()
                if SAMPLE_DIR.resolve() not in source.parents or not source.is_file() or source.is_symlink():
                    raise SystemExit(f"Manifest file is not a regular file: {relative}")
                archive.write(source, arcname=relative.replace("\\", "/"))
        os.replace(tmp_path, target)
        replaced = True
    finally:
        # SystemExit is not an Exception, so a rejected path must still drop the temp zip.
        if not replaced and tmp_path.exists():
            tmp_path.unlink()
    return target


def _remove_tree(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)


def _swap_examples(built: Path, target: Path) -> None:
    """Put built in place of target. A non-empty target cannot be replaced in one step."""
    old = target.with_name(target.name + ".old")
    _remove_tree(old)
    moved_old = False
    try:
        if target.exists():
            os.replace(target, old)
            moved_old = True
        os.replace(built, target)
    except BaseException:
        if moved_old and old.exists() and not target.exists():
            os.replace(old, target)
        raise
    _remove_tree(old)


def build_examples(data_dir: Path) -> Path:
    """Write data/samples/examples from the catalog recipes.

    A failed build leaves the previous examples folder in place.
    """
    from app.core.dispatcher import EXAMPLE_KEYS, EXAMPLE_RECIPES, run_example
    from app.samples import load_manifest

    before = {entry["id"]: entry["sha256"] for entry in load_manifest()}
    folder = data_dir / "samples"
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "examples"
    tmp = Path(tempfile.mkdtemp(prefix="trajmap-examples-", dir=folder))
    placed = False
    try:
        record = {"analyses": {}}
        for key in EXAMPLE_KEYS:
            out = tmp / key
            out.mkdir()
            names = run_example(key, out)
            recipe = EXAMPLE_RECIPES[key]
            record["analyses"][key] = {
                "inputs": list(recipe["inputs"]),
                "parameters": dict(recipe["parameters"]),
                "outputs": [
                    {"name": name, "size_bytes": (out / name).stat().st_size}
                    for name in names
                ],
            }
        (tmp / "examples.json").write_text(
            json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
        after = {entry["id"]: entry["sha256"] for entry in load_manifest()}
        if after != before:
            raise SystemExit("Sample catalog files changed during the examples build.")
        _swap_examples(tmp, target)
        placed = True
    finally:
        if not placed:
            _remove_tree(tmp)
            leftover = target.with_name(target.name + ".old")
            if leftover.exists() and not target.exists():
                os.replace(leftover, target)
            _remove_tree(leftover)
    return target


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Build the TrajMap sample catalog.")
    sub = parser.add_subparsers(dest="command", required=True)
    matrices = sub.add_parser("matrices", help="Regenerate the committed sample inputs.")
    matrices.add_argument("--source", required=True, help="Folder that contains test_data/.")
    sub.add_parser("verify", help="Check every catalog matrix and print its hash.")
    zip_cmd = sub.add_parser("zip", help="Write data/samples/trajmap-sample-data.zip.")
    zip_cmd.add_argument("--data-dir", default=None, help="Data directory. Default: the app data directory.")
    examples_cmd = sub.add_parser("examples", help="Write data/samples/examples from the catalog recipes.")
    examples_cmd.add_argument("--data-dir", default=None, help="Data directory. Default: the app data directory.")
    args = parser.parse_args(argv)
    if args.command == "matrices":
        build_matrices(Path(args.source))
    elif args.command == "verify":
        verify()
    else:
        from app import config

        data_dir = Path(args.data_dir) if args.data_dir else Path(config.DATA_DIR)
        if args.command == "examples":
            written = build_examples(data_dir)
        else:
            written = build_zip(data_dir)
        print(written)


if __name__ == "__main__":
    main()
