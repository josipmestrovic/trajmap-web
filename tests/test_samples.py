"""The committed sample catalog and the routes that serve it."""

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


def test_manifest_matches_every_catalog_file():
    import hashlib
    import json

    from app.samples import load_manifest, public_manifest

    entries = load_manifest()
    ids = [entry["id"] for entry in entries]
    assert len(ids) == len(set(ids))
    assert "sample_matrix" not in ids
    raw = json.dumps(public_manifest())
    assert "rel_path" not in raw
    assert "sample_data" not in raw
    for entry in entries:
        path = SAMPLE / entry["rel_path"]
        assert path.is_file()
        assert not path.is_symlink()
        data = path.read_bytes()
        assert b"\r" not in data
        assert entry["size_bytes"] == len(data)
        assert entry["sha256"] == hashlib.sha256(data).hexdigest()
        assert ".." not in Path(entry["rel_path"]).parts


def _client():
    from app import create_app

    app = create_app()
    return app, app.test_client()


def test_sample_api_lists_files_without_paths_or_a_cookie():
    _app, client = _client()
    response = client.get("/api/samples")
    assert response.status_code == 200
    assert response.headers.getlist("Set-Cookie") == []
    assert response.headers["X-Robots-Tag"] == "noindex, nofollow"
    assert "Cache-Control" not in response.headers or response.headers.get("Cache-Control") != "no-store"
    body = response.get_json()
    ids = [item["id"] for item in body["files"]]
    assert "avg1A" in ids
    assert "test_protein" in ids
    raw = response.get_data(as_text=True)
    assert "rel_path" not in raw
    assert "sample_data" not in raw
    assert ":\\" not in raw


def test_sample_file_download_is_an_attachment_and_a_miss_is_404():
    from app.samples import load_manifest

    app, client = _client()
    for entry in load_manifest():
        response = client.get("/samples/files/" + entry["id"])
        assert response.status_code == 200
        assert response.headers.getlist("Set-Cookie") == []
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert entry["filename"] in response.headers["Content-Disposition"]
        assert "matrices/" not in response.headers["Content-Disposition"]
        assert response.data == (SAMPLE / entry["rel_path"]).read_bytes()
    for bad in ("does-not-exist", "../app/config.py", "avg1A/extra", "sample_matrix"):
        missing = client.get("/samples/files/" + bad)
        assert missing.status_code == 404
        assert missing.headers.getlist("Set-Cookie") == []
    limiter = app.extensions["trajmap_lookup_limiter"]
    before = len(limiter._events.get("127.0.0.1", []))
    client.get("/samples/files/does-not-exist")
    after = len(limiter._events.get("127.0.0.1", []))
    assert after == before


def test_samples_page_lists_every_entry_and_the_nav_link():
    from app.samples import load_manifest

    _app, client = _client()
    response = client.get("/samples")
    assert response.status_code == 200
    assert response.headers.getlist("Set-Cookie") == []
    text = response.get_data(as_text=True)
    assert 'href="/samples"' in text
    assert "Sample inputs prepared by the authors. Use them to check the expected file formats, try any analysis, or view example results." in text
    assert "/samples/bundle.zip" in text
    for key in ("preprocessing", "map", "shift", "average", "difference"):
        assert "/example/" + key in text
        assert "/analyze?sample=" + key in text
        assert "Try in analyzer" in text
        assert "View example result" in text
        assert "Sample data" in text
        assert " bytes" not in text
    assert "Matrix CSV" in text
    assert "Heatmap PNG" in text
    assert "Line graph PNG + CSV" in text
    assert "Average CSV + heatmap PNG" in text
    assert "Difference CSV" in text
    assert "Difference CSV + PNG" not in text
    assert "Download files" in text
    assert "coming soon" not in text.lower()
    for entry in load_manifest():
        assert entry["display_name"] in text
        assert "/samples/files/" + entry["id"] in text


def test_missing_sample_zip_is_404(caplog):
    import logging

    _app, client = _client()
    with caplog.at_level(logging.WARNING):
        response = client.get("/samples/bundle.zip")
    assert response.status_code == 404
    assert "build_samples.py zip" in caplog.text


def test_built_sample_zip_contains_exactly_the_manifest_files():
    import zipfile

    from app.samples import bundle_path, load_manifest

    _app, client = _client()
    import importlib.util

    from app import config

    spec = importlib.util.spec_from_file_location("build_samples", ROOT / "scripts" / "build_samples.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.build_zip(Path(config.DATA_DIR))
    response = client.get("/samples/bundle.zip")
    assert response.status_code == 200
    assert response.headers.getlist("Set-Cookie") == []
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.mimetype == "application/zip"
    archive = zipfile.ZipFile(bundle_path())
    names = archive.namelist()
    expected = [entry["rel_path"] for entry in load_manifest()]
    assert names == expected
    assert all("\\" not in name for name in names)
    for entry in load_manifest():
        assert archive.read(entry["rel_path"]) == (SAMPLE / entry["rel_path"]).read_bytes()


def test_cleanup_leaves_the_sample_zip_and_catalog():
    from app import config, db
    from app.retention import run_cleanup
    from app.samples import bundle_path
    import importlib.util

    spec = importlib.util.spec_from_file_location("build_samples", ROOT / "scripts" / "build_samples.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    db.init_db()
    module.build_zip(Path(config.DATA_DIR))
    module.build_examples(Path(config.DATA_DIR))
    marker = SAMPLE / "protein_matrix.csv"
    before = marker.read_bytes()
    example = Path(config.DATA_DIR) / "samples" / "examples" / "examples.json"
    example_before = example.read_bytes()
    run_cleanup()
    assert bundle_path().is_file()
    assert marker.read_bytes() == before
    assert example.read_bytes() == example_before


def test_the_old_sample_matrix_is_still_in_place():
    assert (SAMPLE / "sample_matrix.csv").is_file()


def test_each_catalog_description_matches_the_file():
    from app.samples import load_manifest

    by_id = {entry["id"]: entry for entry in load_manifest()}
    assert "frames 2-51" in by_id["test_protein"]["description"]
    assert "frames 2-50" not in by_id["test_protein"]["description"]
    for sample_id in ("avg1A", "avg2A", "avg3A", "avg1B", "avg2B", "avg3B"):
        text = by_id[sample_id]["description"].lower()
        assert "replica" in text
        assert "averaged into one map" not in text
        assert "difference between" not in text
    for sample_id in ("avg_30223", "avg_30671"):
        text = by_id[sample_id]["description"].lower()
        assert "average" in text
        assert "difference between the averaged maps" not in text


def _build_module():
    import importlib.util

    spec = importlib.util.spec_from_file_location("build_samples", ROOT / "scripts" / "build_samples.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_examples_build_twice_and_leave_the_catalog_unchanged():
    import hashlib
    import json

    from app import config
    from app.samples import load_manifest

    before = {
        entry["id"]: hashlib.sha256((SAMPLE / entry["rel_path"]).read_bytes()).hexdigest()
        for entry in load_manifest()
    }
    module = _build_module()
    first = module.build_examples(Path(config.DATA_DIR))
    second = module.build_examples(Path(config.DATA_DIR))
    assert first == second
    assert first.is_dir()
    record = json.loads((first / "examples.json").read_text(encoding="utf-8"))
    assert list(record["analyses"]) == [
        "preprocessing", "map", "shift", "average", "difference",
    ]
    assert [item["name"] for item in record["analyses"]["preprocessing"]["outputs"]] == ["matrix.csv"]
    assert not (first / "preprocessing" / "traj2pdb_output.pdb").exists()
    assert [item["name"] for item in record["analyses"]["difference"]["outputs"]] == ["difference.csv"]
    assert "map.png" not in [item["name"] for item in record["analyses"]["difference"]["outputs"]]
    raw = json.dumps(record)
    assert "sample_data" not in raw
    assert ":\\" not in raw
    shift = record["analyses"]["shift"]["parameters"]
    assert shift["res1"] == 46 and shift["res2"] == 47
    assert shift["time1"] == 2 and shift["time2"] == 51
    for entry in load_manifest():
        digest = hashlib.sha256((SAMPLE / entry["rel_path"]).read_bytes()).hexdigest()
        assert digest == before[entry["id"]]
        assert digest == entry["sha256"]
    leftovers = list((Path(config.DATA_DIR) / "samples").glob("trajmap-examples-*"))
    leftovers += list((Path(config.DATA_DIR) / "samples").glob("examples.old"))
    assert leftovers == []


def test_example_pages_and_files_are_public_and_a_miss_is_404(caplog):
    import logging

    from app import config

    module = _build_module()
    module.build_examples(Path(config.DATA_DIR))
    app, client = _client()
    listing = client.get("/samples")
    assert listing.status_code == 200
    listing_text = listing.get_data(as_text=True)
    for key in ("preprocessing", "map", "shift", "average", "difference"):
        assert "/example/" + key in listing_text
        response = client.get("/example/" + key)
        assert response.status_code == 200
        assert response.headers.getlist("Set-Cookie") == []
        assert response.headers["X-Robots-Tag"] == "noindex, nofollow"
        if key in ("map", "shift", "average"):
            assert response.headers.get("Cache-Control") == "no-store"
            assert response.headers.get("Vary") == "Cookie"
        else:
            assert response.headers.get("Cache-Control") != "no-store"
        text = response.get_data(as_text=True)
        assert "/samples/files/" in text
        assert "sample_data" not in text
        assert "Try it yourself" in text
        assert "Example result" in text
        assert "/analyze?sample=" + key in text
        if key in ("map", "shift", "average"):
            assert text.count('data-render-file="map.png"') + text.count('data-render-file="graph.png"') + text.count('data-render-file="shift.csv"') <= 2
            assert 'id="render-downloads"' in text
        if key in ("map", "shift", "average"):
            assert 'id="edit-panel"' in text
            assert "result.js" in text
            assert f'data-render-url="/api/examples/{key}/renders"' in text
        else:
            assert 'id="edit-panel"' not in text
            assert "result.js" not in text
    preprocessing = client.get("/example/preprocessing").get_data(as_text=True)
    assert "2-51" in preprocessing
    assert "2-50" not in preprocessing
    molecule_row = preprocessing.split("<th>Molecule</th>", 1)[1]
    assert "Protein" in molecule_row.split("</tr>", 1)[0]
    png = client.get("/samples/examples/map/map.png")
    assert png.status_code == 200
    assert png.mimetype == "image/png"
    assert png.headers["Content-Disposition"].startswith("attachment")
    assert png.headers["X-Content-Type-Options"] == "nosniff"
    assert png.headers.getlist("Set-Cookie") == []
    inline = client.get("/samples/examples/map/map.png?inline=1")
    assert inline.status_code == 200
    assert inline.mimetype == "image/png"
    assert "attachment" not in inline.headers.get("Content-Disposition", "")
    csv_inline = client.get("/samples/examples/difference/difference.csv?inline=1")
    assert csv_inline.headers["Content-Disposition"].startswith("attachment")
    csv_file = client.get("/samples/examples/difference/difference.csv")
    assert csv_file.status_code == 200
    assert csv_file.mimetype == "text/csv"
    assert "difference.csv" in csv_file.headers["Content-Disposition"]
    from app.samples import example_output_path

    assert example_output_path("map", "../map.png") is None
    for bad in (
        "/example/nope",
        "/samples/examples/map/missing.png",
        "/samples/examples/nope/map.png",
        "/samples/examples/difference/map.png",
    ):
        missing = client.get(bad)
        assert missing.status_code == 404
        assert missing.headers.getlist("Set-Cookie") == []
    limiter = app.extensions["trajmap_lookup_limiter"]
    before = len(limiter._events.get("127.0.0.1", []))
    client.get("/example/nope")
    after = len(limiter._events.get("127.0.0.1", []))
    assert after == before


def test_example_molecule_label_treats_dna_case_insensitively():
    from flask import render_template

    app, _client_unused = _client()
    with app.test_request_context("/example/preprocessing"):
        for value in ("DNA", "dna", "Dna"):
            page = render_template(
                "example.html",
                analysis="preprocessing",
                description="DNA example",
                inputs=[],
                parameters={"molecule": value, "stride": 1},
                outputs=[],
                edit=None,
                render_sizes={},
            )
            molecule_row = page.split("<th>Molecule</th>", 1)[1].split("</tr>", 1)[0]
            assert "DNA" in molecule_row
            assert "Protein" not in molecule_row
        protein = render_template(
            "example.html",
            analysis="preprocessing",
            description="Protein example",
            inputs=[],
            parameters={"molecule": "protein", "stride": 1},
            outputs=[],
            edit=None,
            render_sizes={},
        )
        molecule_row = protein.split("<th>Molecule</th>", 1)[1].split("</tr>", 1)[0]
        assert "Protein" in molecule_row
        assert "DNA" not in molecule_row


def test_missing_examples_are_404_not_500(caplog):
    import logging

    _app, client = _client()
    with caplog.at_level(logging.WARNING):
        page = client.get("/example/preprocessing")
        output = client.get("/samples/examples/map/map.png")
    assert page.status_code == 404
    assert output.status_code == 404
    assert "build_samples.py examples" in caplog.text


def test_failed_zip_build_removes_the_temp_file(tmp_path, monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location("build_samples", ROOT / "scripts" / "build_samples.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "_manifest_entries", lambda: [{"rel_path": "../outside.csv"}])
    data_dir = tmp_path / "data"
    try:
        module.build_zip(data_dir)
    except SystemExit:
        pass
    else:
        raise AssertionError("A bad manifest path must stop the zip build.")
    leftovers = list((data_dir / "samples").glob("trajmap-sample-*.zip"))
    assert leftovers == []
