import sys
import types
from pathlib import Path

import pytest
from flask import Flask

ROOT = Path(__file__).resolve().parents[1]
CORE_DIR = ROOT / "vendor" / "trajmap"


def _load_core(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MPLBACKEND", "Agg")
    monkeypatch.setitem(sys.modules, "mdtraj", types.ModuleType("mdtraj"))
    monkeypatch.syspath_prepend(str(CORE_DIR))
    monkeypatch.delitem(sys.modules, "TM_CORE", raising=False)
    import TM_CORE

    return TM_CORE


def test_app_imports():
    from app import create_app

    app = create_app()
    assert isinstance(app, Flask)


def test_public_pages_render_the_shared_shell():
    from app import create_app

    client = create_app().test_client()
    for path in ("/", "/analyze", "/samples", "/help"):
        response = client.get(path)
        assert response.status_code == 200, path
        text = response.get_data(as_text=True)
        assert 'id="main"' in text
        assert "css/tokens.css" in text
        assert "Skip to content" in text


def test_core_import_does_not_prompt_or_write(monkeypatch, tmp_path):
    before = set(tmp_path.iterdir())
    core = _load_core(monkeypatch, tmp_path)
    assert core.matrix_average
    assert set(tmp_path.iterdir()) == before


def test_matrix_average_rejects_one_matrix(monkeypatch, tmp_path):
    core = _load_core(monkeypatch, tmp_path)
    with pytest.raises(ValueError, match="At least two matrices are required."):
        core.matrix_average(object())
