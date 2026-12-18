"""Disk and upload-slot helpers."""

import pytest

from app.admission import UploadSlots, storage_is_low


def test_storage_is_low_when_free_space_cannot_cover_the_reserve(monkeypatch):
    from app import admission, config

    monkeypatch.setattr(config, "MIN_FREE_DISK_GIB", 2)
    monkeypatch.setattr(config, "MAX_TOTAL_DATA_GIB", 50)
    monkeypatch.setattr(admission, "free_disk_bytes", lambda: 3 * 1024 ** 3)
    monkeypatch.setattr(admission, "data_usage_bytes", lambda now=None: 0)
    assert storage_is_low(extra_bytes=2 * 1024 ** 3) is True
    assert storage_is_low(extra_bytes=0) is False


def test_storage_is_low_when_the_data_folder_is_over_its_cap(monkeypatch):
    from app import admission, config

    monkeypatch.setattr(config, "MIN_FREE_DISK_GIB", 1)
    monkeypatch.setattr(config, "MAX_TOTAL_DATA_GIB", 1)
    monkeypatch.setattr(admission, "free_disk_bytes", lambda: 100 * 1024 ** 3)
    monkeypatch.setattr(admission, "data_usage_bytes", lambda now=None: 2 * 1024 ** 3)
    assert storage_is_low() is True


def test_an_upload_that_would_cross_the_data_cap_is_refused(monkeypatch):
    from app import admission, config

    monkeypatch.setattr(config, "MIN_FREE_DISK_GIB", 1)
    monkeypatch.setattr(config, "MAX_TOTAL_DATA_GIB", 2)
    monkeypatch.setattr(admission, "free_disk_bytes", lambda: 100 * 1024 ** 3)
    monkeypatch.setattr(admission, "data_usage_bytes", lambda now=None: 1024 ** 3)
    gib = 1024 ** 3
    assert storage_is_low(2 * gib, kept_bytes=gib + 1) is True
    assert storage_is_low(2 * gib, kept_bytes=gib // 2) is False


def test_a_released_slot_returns_the_counters_to_zero():
    gate = UploadSlots()
    assert gate.try_acquire("session-a") is True
    gate.release("session-a")
    assert gate.counts() == (0, 0)


def test_the_per_session_cap_does_not_block_another_session(monkeypatch):
    from app import config

    monkeypatch.setattr(config, "MAX_CONCURRENT_UPLOADS", 1)
    monkeypatch.setattr(config, "MAX_CONCURRENT_UPLOADS_GLOBAL", 2)
    gate = UploadSlots()
    assert gate.try_acquire("one") is True
    assert gate.try_acquire("one") is False
    assert gate.try_acquire("two") is True


def test_check_settings_rejects_a_session_cap_above_the_global_cap(monkeypatch):
    from app import config

    monkeypatch.setattr(config, "MAX_CONCURRENT_UPLOADS", 5)
    monkeypatch.setattr(config, "MAX_CONCURRENT_UPLOADS_GLOBAL", 2)
    with pytest.raises(RuntimeError, match="TRAJMAP_MAX_CONCURRENT_UPLOADS"):
        config.check_settings()


def test_check_settings_rejects_csv_inspection_above_the_file_cap(monkeypatch):
    from app import config

    monkeypatch.setattr(config, "CSV_INSPECT_MAX_MIB", 3000)
    monkeypatch.setattr(config, "MAX_FILE_MIB", 100)
    with pytest.raises(RuntimeError, match="TRAJMAP_CSV_INSPECT_MAX_MIB"):
        config.check_settings()


def test_a_zero_window_is_a_startup_error(monkeypatch):
    import importlib

    from app import config

    monkeypatch.setenv("TRAJMAP_UPLOAD_RATE_WINDOW_SECONDS", "0")
    try:
        with pytest.raises(RuntimeError, match="TRAJMAP_UPLOAD_RATE_WINDOW_SECONDS"):
            importlib.reload(config)
    finally:
        monkeypatch.delenv("TRAJMAP_UPLOAD_RATE_WINDOW_SECONDS", raising=False)
        importlib.reload(config)
