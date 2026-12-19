"""Expired example previews are swept. Catalog and published examples stay."""

import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

_NOW = datetime(2026, 6, 1, tzinfo=timezone.utc)
_PREVIEW = "ab" * 16
_OLD = "2000-01-01T00:00:00+00:00"
_FRESH = "2026-06-01T00:00:00+00:00"


def _ready():
    from app import db

    db.init_db()


def _insert(preview_id: str, analysis: str, created_at: str, status: str = "finished"):
    from app import config

    conn = sqlite3.connect(config.DB_PATH)
    try:
        conn.execute(
            "INSERT INTO renders (job_id, revision, params_json, status, created_at, "
            "example_key, preview_id) VALUES (NULL, 1, '{}', ?, ?, ?, ?)",
            (status, created_at, analysis, preview_id),
        )
        conn.commit()
    finally:
        conn.close()


def _folder(preview_id: str, analysis: str) -> Path:
    from app import config

    folder = Path(config.DATA_DIR) / "sample-previews" / preview_id / analysis / "1"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "map.png").write_bytes(b"preview")
    return folder.parent


def _stamp(path: Path, when: datetime) -> None:
    stamp = when.timestamp()
    for item in [path, *path.rglob("*")]:
        os.utime(item, (stamp, stamp))


def test_cleanup_removes_one_expired_analysis_and_keeps_a_fresh_one():
    from app import config
    from app.retention import run_cleanup

    _ready()
    _insert(_PREVIEW, "map", _OLD)
    _insert(_PREVIEW, "shift", _FRESH)
    expired = _folder(_PREVIEW, "map")
    fresh = _folder(_PREVIEW, "shift")
    samples = Path(config.DATA_DIR) / "samples" / "examples"
    samples.mkdir(parents=True, exist_ok=True)
    marker = samples / "keep.txt"
    marker.write_text("keep", encoding="utf-8")
    catalog = Path(__file__).resolve().parents[1] / "app" / "sample_data" / "protein_matrix.csv"
    before = catalog.read_bytes()

    assert run_cleanup(_NOW) == []
    assert not expired.exists()
    assert fresh.is_dir()
    assert (Path(config.DATA_DIR) / "sample-previews" / _PREVIEW).is_dir()
    assert marker.is_file()
    assert catalog.read_bytes() == before
    conn = sqlite3.connect(config.DB_PATH)
    try:
        left = list(conn.execute("SELECT example_key FROM renders WHERE preview_id = ?", (_PREVIEW,)))
    finally:
        conn.close()
    assert left == [("shift",)]


def test_cleanup_spares_a_running_preview_and_dry_run_deletes_nothing():
    from app import config
    from app.retention import run_cleanup

    _ready()
    _insert(_PREVIEW, "map", _OLD, status="running")
    folder = _folder(_PREVIEW, "map")
    report = run_cleanup(_NOW, dry_run=True)
    assert report["previews"] == []
    assert folder.is_dir()
    run_cleanup(_NOW)
    assert folder.is_dir()
    conn = sqlite3.connect(config.DB_PATH)
    try:
        status = conn.execute(
            "SELECT status FROM renders WHERE preview_id = ?", (_PREVIEW,)
        ).fetchone()[0]
    finally:
        conn.close()
    assert status == "running"
    assert (Path(config.DATA_DIR) / "sample-previews" / _PREVIEW / "map").is_dir()


def test_cleanup_removes_an_old_orphan_and_the_empty_visitor_folder():
    from app import config
    from app.retention import run_cleanup

    _ready()
    orphan = _folder(_PREVIEW, "average")
    _stamp(orphan, _NOW - timedelta(hours=48))
    report = run_cleanup(_NOW, dry_run=True)
    assert f"{_PREVIEW}/average" in report["previews"]
    assert orphan.is_dir()
    run_cleanup(_NOW)
    assert not orphan.exists()
    assert not (Path(config.DATA_DIR) / "sample-previews" / _PREVIEW).exists()


def test_dry_run_lists_an_expired_preview_and_deletes_nothing():
    from app.retention import run_cleanup

    _ready()
    _insert(_PREVIEW, "map", _OLD)
    folder = _folder(_PREVIEW, "map")
    report = run_cleanup(_NOW, dry_run=True)
    assert f"{_PREVIEW}/map" in report["previews"]
    assert folder.is_dir()
    conn = sqlite3.connect(__import__("app").config.DB_PATH)
    try:
        count = conn.execute("SELECT COUNT(*) FROM renders").fetchone()[0]
    finally:
        conn.close()
    assert count == 1
