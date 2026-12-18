"""Disk space and how many uploads may run at once.

The counters live in this process. That is correct only while gunicorn runs
one worker. A restart clears them. If workers is raised above 1, move this
to SQLite or nginx first.
"""

from __future__ import annotations

import shutil
import threading
import time
from pathlib import Path

from . import config

_GIB = 1024 ** 3
_CACHE_SECONDS = 60


class _UsageCache:
    def __init__(self) -> None:
        self.nbytes = 0
        self.at = 0.0
        self.lock = threading.Lock()


_usage = _UsageCache()


def _walk_bytes(root: Path) -> int:
    total = 0
    if not root.is_dir():
        return 0
    for path in root.rglob("*"):
        try:
            if path.is_file() and not path.is_symlink():
                total += path.stat().st_size
        except OSError:
            continue
    return total


def data_usage_bytes(now: float | None = None) -> int:
    """Bytes under the sessions directory, cached for one minute."""
    moment = time.monotonic() if now is None else now
    with _usage.lock:
        if moment - _usage.at < _CACHE_SECONDS and _usage.at:
            return _usage.nbytes
        _usage.nbytes = _walk_bytes(config.SESSIONS_DIR)
        _usage.at = moment
        return _usage.nbytes


def free_disk_bytes() -> int:
    """Free bytes on the disk that holds the data directory."""
    path = config.DATA_DIR if config.DATA_DIR.exists() else config.DATA_DIR.parent
    return shutil.disk_usage(path).free


def storage_is_low(extra_bytes: int = 0, kept_bytes: int | None = None) -> bool:
    """True when free space or the data folder cannot take this request.

    extra_bytes is reserved on the disk. An upload passes about twice the
    file, because the body is spooled and then copied. kept_bytes is the
    copy that stays in the data folder. It defaults to extra_bytes.
    """
    disk = max(0, int(extra_bytes))
    kept = disk if kept_bytes is None else max(0, int(kept_bytes))
    if free_disk_bytes() < config.MIN_FREE_DISK_GIB * _GIB + disk:
        return True
    return data_usage_bytes() + kept > config.MAX_TOTAL_DATA_GIB * _GIB


class UploadSlots:
    """In-flight uploads. The per-client key is the session id."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_session: dict[str, int] = {}
        self._global = 0

    def try_acquire(self, session_id: str) -> bool:
        with self._lock:
            per_client = self._by_session.get(session_id, 0)
            if per_client >= config.MAX_CONCURRENT_UPLOADS:
                return False
            if self._global >= config.MAX_CONCURRENT_UPLOADS_GLOBAL:
                return False
            self._by_session[session_id] = per_client + 1
            self._global += 1
            return True

    def release(self, session_id: str) -> None:
        with self._lock:
            self._global = max(0, self._global - 1)
            left = self._by_session.get(session_id, 0) - 1
            if left <= 0:
                self._by_session.pop(session_id, None)
            else:
                self._by_session[session_id] = left

    def counts(self) -> tuple[int, int]:
        """Global count, then how many sessions still hold a slot."""
        with self._lock:
            return self._global, len(self._by_session)


slots = UploadSlots()
