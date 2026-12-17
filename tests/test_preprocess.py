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
    assert result["n_frames"] == 1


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


def test_cwd_is_restored_when_the_core_raises(monkeypatch, tmp_path):
    topology = tmp_path / "topology.pdb"
    trajectory = tmp_path / "trajectory.pdb"
    topology.write_text("topology", encoding="utf-8")
    trajectory.write_text("trajectory", encoding="utf-8")
    fake = types.ModuleType("TM_CORE")

    def traj2pdb2csv(*_args, **_kwargs):
        raise ValueError("Number of frames mismatch!")

    fake.traj2pdb2csv = traj2pdb2csv
    monkeypatch.setitem(sys.modules, "TM_CORE", fake)
    previous = Path.cwd()

    with pytest.raises(TrajMapError, match="Number of frames mismatch"):
        preprocess(topology, trajectory, 1, "protein", tmp_path / "out.csv", tmp_path / "work")

    assert Path.cwd() == previous


def _point_data_at(monkeypatch, tmp_path):
    from app import config

    data = tmp_path / "data"
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SESSIONS_DIR", data / "sessions")
    monkeypatch.setattr(config, "DB_PATH", data / "trajmap.db")
    return data


def test_api_queues_preprocess_and_rejects_old_names(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app import create_app

    client = create_app().test_client()
    client.get("/")
    with client.session_transaction() as flask_session:
        session_id = flask_session["sid"]
    from app import sessions

    uploads = sessions.session_dir(session_id) / "uploads"
    (uploads / "topology.pdb").write_bytes(b"ATOM\n")
    (uploads / "trajectory.pdb").write_bytes(b"ATOM\n")
    accepted = client.post("/api/jobs", json={
        "function": "preprocess",
        "params": {
            "topology_path": "uploads/topology.pdb",
            "trajectory_path": "uploads/trajectory.pdb",
            "stride": 1,
            "molecule": "protein",
        },
    })
    assert accepted.status_code == 200
    body = accepted.get_json()
    assert body["status"] == "queued"
    assert body["job_id"]
    assert (data / "trajmap.db").is_file()

    for name in ("traj2pdb", "pdb2csv", "matrix2shift", "shift2graph"):
        rejected = client.post("/api/jobs", json={"function": name, "params": {}})
        assert rejected.status_code == 400
        assert rejected.get_json()["error"] == f"Unknown function: {name}"


def test_dispatcher_sends_preprocess_into_the_job_directory(monkeypatch, tmp_path):
    data = _point_data_at(monkeypatch, tmp_path)
    from app.core import dispatcher

    seen = []

    def fake_preprocess(topology, trajectory, stride, molecule, out_csv, workdir):
        seen.append({
            "stride": stride,
            "out_csv": Path(out_csv),
            "workdir": Path(workdir),
        })
        return {"n_residues": 12, "n_frames": 1, "molecule": molecule}

    monkeypatch.setattr(dispatcher, "preprocess", fake_preprocess)
    session_id = "session-one"
    params = {
        "topology_path": "uploads/topology.pdb",
        "trajectory_path": "uploads/trajectory.pdb",
        "molecule": "protein",
    }

    result = dispatcher.run_job(
        "preprocess",
        {**params, "stride": "2"},
        session_id,
        "job-two",
    )
    assert result["outputs"] == ["matrix.csv"]
    job_dir = data / "sessions" / session_id / "results" / "job-two"
    assert seen[0]["workdir"] == job_dir
    assert seen[0]["out_csv"] == job_dir / "matrix.csv"
    assert type(seen[0]["stride"]) is int
    assert seen[0]["stride"] == 2

    dispatcher.run_job("preprocess", params, session_id, "job-default")
    assert type(seen[1]["stride"]) is int
    assert seen[1]["stride"] == 1

    with pytest.raises(TrajMapError, match="topology_path and trajectory_path"):
        dispatcher.run_job(
            "preprocess",
            {"trajectory_path": "uploads/trajectory.pdb"},
            session_id,
            "job-missing-topology",
        )
    with pytest.raises(TrajMapError, match="topology_path and trajectory_path"):
        dispatcher.run_job(
            "preprocess",
            {"topology_path": "uploads/topology.pdb"},
            session_id,
            "job-missing-trajectory",
        )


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


def _synthetic_dna(path: Path) -> Path:
    import mdtraj as md
    from mdtraj.core.element import carbon, nitrogen, oxygen, phosphorus
    from mdtraj.core.topology import Topology

    topology = Topology()
    chain = topology.add_chain()
    residue = topology.add_residue("DA", chain, resSeq=1)
    topology.add_atom("P", phosphorus, residue)
    topology.add_atom("O5'", oxygen, residue)
    topology.add_atom("C5'", carbon, residue)
    topology.add_atom("N9", nitrogen, residue)
    xyz = np.zeros((1, topology.n_atoms, 3), dtype=np.float32)
    xyz[0, :, 0] = np.arange(topology.n_atoms)
    md.Trajectory(xyz, topology).save_pdb(str(path))
    return path


def test_dna_file_as_protein_names_the_molecule_type(tmp_path):
    pytest.importorskip("mdtraj")
    dna = _synthetic_dna(tmp_path / "dna.pdb")
    with pytest.raises(TrajMapError, match="^The file has no protein atoms. Check the molecule type.$"):
        preprocess(dna, dna, 1, "protein", tmp_path / "out.csv", tmp_path / "work")


def test_protein_file_as_dna_names_the_molecule_type(tmp_path):
    pytest.importorskip("mdtraj")
    protein = _synthetic_protein(tmp_path / "protein.pdb")
    with pytest.raises(TrajMapError, match="^The file has no DNA atoms. Check the molecule type.$"):
        preprocess(protein, protein, 1, "dna", tmp_path / "out.csv", tmp_path / "work")


def test_csv2matrix_drops_an_empty_reference_column(tmp_path):
    from app.core.trajmap_core import csv2matrix

    csv_path = tmp_path / "reference.csv"
    csv_path.write_text("1,2,3\n,1.0,2.0\n,3.0,4.0\n", encoding="utf-8")

    matrix = csv2matrix(str(csv_path))

    assert matrix.shape == (2, 2)
    assert matrix.iloc[0].tolist() == [1.0, 2.0]


def test_csv2matrix_still_rejects_other_empty_columns(tmp_path):
    from app.core.trajmap_core import csv2matrix

    later = tmp_path / "later.csv"
    later.write_text("1,2\n1.0,\n2.0,3.0\n", encoding="utf-8")
    with pytest.raises(TrajMapError, match="The CSV contains empty \\(NaN\\) values"):
        csv2matrix(str(later))

    after_reference = tmp_path / "after-reference.csv"
    after_reference.write_text("1,2,3\n,1.0,\n,2.0,3.0\n", encoding="utf-8")
    with pytest.raises(TrajMapError, match="The CSV contains empty \\(NaN\\) values"):
        csv2matrix(str(after_reference))


def test_csv2matrix_rejects_a_file_whose_only_column_is_empty(tmp_path):
    from app.core.trajmap_core import csv2matrix

    csv_path = tmp_path / "only-empty.csv"
    csv_path.write_text("1\nnan\nnan\n", encoding="utf-8")
    with pytest.raises(TrajMapError, match="The CSV matrix has no data"):
        csv2matrix(str(csv_path))


def test_preprocess_synthetic_protein(tmp_path):
    pytest.importorskip("mdtraj")
    from app.core.core_adapter import render_map
    from app.core.trajmap_core import csv2matrix

    pdb = _synthetic_protein(tmp_path / "protein.pdb")
    out_csv = tmp_path / "matrix.csv"
    workdir = tmp_path / "work"
    previous = Path.cwd()

    result = preprocess(pdb, pdb, 1, "protein", out_csv, workdir)

    assert Path.cwd() == previous
    assert out_csv.is_file()
    assert (workdir / "traj2pdb_output.pdb").is_file()
    assert result["molecule"] == "protein"
    assert result["n_residues"] == 12
    assert result["n_frames"] == 1

    matrix = csv2matrix(str(out_csv))
    assert matrix.shape == (12, 1)
    map_path = tmp_path / "map.png"
    drawn = render_map(
        matrix,
        map_path,
        "synthetic",
        x_major=25,
        x_minor=5,
        y_major=20,
        y_minor=5,
        vmin=0.0,
        vmax=7.0,
        cmap=0,
        aspect=0,
    )
    assert map_path.is_file()
    assert drawn["n_residues"] == 12
    assert drawn["n_frames"] == 1
