import os
import sys
import types
from pathlib import Path

import numpy as np
import pytest

from app.core.core_adapter import preprocess
from app.core.errors import TrajMapError


def test_adapter_imports_without_mdtraj(monkeypatch):
    monkeypatch.delitem(sys.modules, "TM_CORE", raising=False)
    monkeypatch.delitem(sys.modules, "mdtraj", raising=False)
    monkeypatch.delitem(sys.modules, "app.core.core_adapter", raising=False)

    import app.core.core_adapter as adapter

    assert "TM_CORE" not in sys.modules
    assert "mdtraj" not in sys.modules
    assert callable(adapter.preprocess)


def test_bad_stride_raises_before_the_core(monkeypatch):
    monkeypatch.delitem(sys.modules, "TM_CORE", raising=False)
    with pytest.raises(TrajMapError, match="stride"):
        preprocess("missing.pdb", "missing.pdb", 0, "protein", "out.csv", "work")
    assert "TM_CORE" not in sys.modules


def test_bad_molecule_raises_before_the_core(monkeypatch):
    monkeypatch.delitem(sys.modules, "TM_CORE", raising=False)
    with pytest.raises(TrajMapError, match="molecule"):
        preprocess("missing.pdb", "missing.pdb", 1, "RNA", "out.csv", "work")
    assert "TM_CORE" not in sys.modules


def test_missing_file_raises_before_the_core(monkeypatch, tmp_path):
    monkeypatch.delitem(sys.modules, "TM_CORE", raising=False)
    missing = tmp_path / "no-such.pdb"
    with pytest.raises(TrajMapError, match="Could not read the trajectory or topology file"):
        preprocess(missing, missing, 1, "protein", tmp_path / "out.csv", tmp_path / "work")
    assert "TM_CORE" not in sys.modules


def _install_stub(monkeypatch, calls):
    fake = types.ModuleType("TM_CORE")

    def traj2pdb2csv(topology, trajectories, stride, protein_or_dna, savename):
        calls.append({
            "topology": topology,
            "trajectories": trajectories,
            "stride": stride,
            "molecule": protein_or_dna,
            "savename": savename,
            "cwd": os.getcwd(),
        })
        Path(savename).write_text("1,2\n,1.5\n", encoding="utf-8")

    fake.traj2pdb2csv = traj2pdb2csv
    monkeypatch.setitem(sys.modules, "mdtraj", types.ModuleType("mdtraj"))
    monkeypatch.setitem(sys.modules, "TM_CORE", fake)


def test_dna_is_normalized_to_lowercase(monkeypatch, tmp_path):
    topology = tmp_path / "topology.pdb"
    trajectory = tmp_path / "trajectory.pdb"
    topology.write_text("topology", encoding="utf-8")
    trajectory.write_text("trajectory", encoding="utf-8")
    calls = []
    _install_stub(monkeypatch, calls)

    result = preprocess(
        topology,
        trajectory,
        1,
        "DNA",
        tmp_path / "matrix.csv",
        tmp_path / "work",
    )

    assert calls[0]["molecule"] == "dna"
    assert result["molecule"] == "dna"
    assert result["n_residues"] == 1
    assert result["n_frames"] == 2


def test_relative_paths_reach_the_core_as_absolute(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    Path("topology.pdb").write_text("topology", encoding="utf-8")
    Path("trajectory.pdb").write_text("trajectory", encoding="utf-8")
    calls = []
    _install_stub(monkeypatch, calls)

    preprocess("topology.pdb", "trajectory.pdb", 1, "protein", "out/matrix.csv", "work")

    call = calls[0]
    assert Path(call["topology"]).is_absolute()
    assert Path(call["trajectories"]).is_absolute()
    assert Path(call["savename"]).is_absolute()
    assert Path(call["topology"]) == (tmp_path / "topology.pdb").resolve()
    assert Path(call["trajectories"]) == (tmp_path / "trajectory.pdb").resolve()
    assert Path(call["savename"]) == (tmp_path / "out" / "matrix.csv").resolve()
    assert Path(call["cwd"]) == (tmp_path / "work").resolve()


def _synthetic_protein(path: Path) -> Path:
    import mdtraj as md
    from mdtraj.core.element import carbon, nitrogen, oxygen
    from mdtraj.core.topology import Topology

    topology = Topology()
    chain = topology.add_chain()
    n_residues = 12
    for index in range(n_residues):
        residue = topology.add_residue("ALA", chain, resSeq=index + 1)
        topology.add_atom("N", nitrogen, residue)
        topology.add_atom("CA", carbon, residue)
        topology.add_atom("C", carbon, residue)
        topology.add_atom("O", oxygen, residue)

    n_atoms = topology.n_atoms
    n_frames = 2
    rng = np.random.default_rng(7)
    xyz = rng.normal(0, 1, size=(n_frames, n_atoms, 3)).astype(np.float32)
    xyz[:, :, 0] += np.arange(n_atoms) * 1.5
    md.Trajectory(xyz, topology).save_pdb(str(path))
    return path


def test_preprocess_synthetic_protein(tmp_path):
    pytest.importorskip("mdtraj")
    pdb = _synthetic_protein(tmp_path / "protein.pdb")
    out_csv = tmp_path / "matrix.csv"
    workdir = tmp_path / "work"
    previous = Path.cwd()

    result = preprocess(pdb, pdb, 1, "protein", out_csv, workdir)

    assert Path.cwd() == previous
    assert out_csv.is_file()
    assert (workdir / "traj2pdb_output.pdb").is_file()
    assert result["molecule"] == "protein"
    assert result["n_residues"] >= 1
    assert result["n_frames"] >= 1
