"""Limits checked while a job runs. A hit is a reason to stop that job.

Watchers return None or a LimitEvent. A watcher that cannot measure returns
None. The worker stores resource_limit only when the child is still alive.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from . import admission, config, jobs, sessions
from .core.errors import TrajMapError

logger = logging.getLogger("trajmap.limits")

_MIB = 1024 * 1024
_GIB = 1024 * 1024 * 1024

# csv_from_job is a parent id, handled separately. The session log is not here.
_INPUT_KEYS = {
    "preprocess": ("topology_path", "trajectory_path"),
    "validate_csv": ("csv_path",),
    "matrix2map": ("csv_path",),
    "matrix2shift": ("csv_path",),
    "shift2graph": ("shift_csv_path",),
    "shift": ("csv_path",),
    "matrix_average": ("csv_paths",),
    "matrix_subtract": ("csv_path_a", "csv_path_b"),
}


class LimitEvent:
    """One limit that was crossed. limit_value is MiB, or GiB for disk."""

    def __init__(self, kind: str, limit_value: int):
        self.kind = kind
        self.limit_value = int(limit_value)


def _file_size(path: Path) -> int:
    try:
        if path.is_symlink() or not path.is_file():
            return 0
        return path.stat().st_size
    except OSError:
        return 0


def _directory_size(folder: Path) -> int:
    if folder.is_symlink() or not folder.is_dir():
        return 0
    total = 0
    try:
        children = list(folder.rglob("*"))
    except OSError:
        return 0
    for path in children:
        total += _file_size(path)
    return total


def workspace_bytes(job: dict) -> int:
    """Bytes in this job's results plus each distinct input file once."""
    total = _directory_size(
        config.SESSIONS_DIR / job["session_id"] / "results" / job["id"]
    )
    seen: set[Path] = set()
    params = job.get("params") or {}
    for key in _INPUT_KEYS.get(job.get("function") or "", ()):
        value = params.get(key)
        relatives = value if isinstance(value, list) else [value]
        for relative in relatives:
            from .samples import resolve_input, sample_id_of

            if sample_id_of(relative) is None and not isinstance(relative, str):
                continue
            try:
                if isinstance(relative, str):
                    named = config.SESSIONS_DIR / job["session_id"] / relative
                    if named.is_symlink():
                        continue
                resolved = resolve_input(job["session_id"], relative)
            except (ValueError, OSError):
                continue
            except TrajMapError:
                continue
            if resolved in seen or resolved.is_symlink():
                continue
            seen.add(resolved)
            total += _file_size(resolved)
    parent_id = params.get("csv_from_job")
    if isinstance(parent_id, str):
        parent = jobs.get_job(parent_id)
        if parent is not None:
            csv_name = {
                "preprocess": "matrix.csv",
                "matrix_average": "average.csv",
                "matrix_subtract": "difference.csv",
            }.get(parent.get("function"), "matrix.csv")
            matrix = (
                config.SESSIONS_DIR
                / parent["session_id"]
                / "results"
                / parent["id"]
                / csv_name
            )
            if matrix not in seen:
                total += _file_size(matrix)
    return total


def free_disk_bytes():
    """Free bytes on the data disk, or None when that cannot be read.

    Delegates to admission so the data directory and its parent are handled
    in one place. The job watcher is patched separately from admission.
    """
    try:
        return admission.free_disk_bytes()
    except OSError:
        logger.exception("Could not read free space on the data disk.")
        return None


def disk_watcher():
    """None, or a disk event. A check that fails is not an event."""
    try:
        free = free_disk_bytes()
    except Exception:
        logger.exception("Could not read free space on the data disk.")
        return None
    if free is None:
        return None
    limit = config.MIN_FREE_DISK_GIB
    if free < limit * _GIB:
        return LimitEvent("disk", limit)
    return None


def _vm_rss_bytes(status: str) -> int | None:
    """VmRSS from a /proc status file, or None when that line is missing."""
    for line in status.splitlines():
        if not line.startswith("VmRSS:"):
            continue
        parts = line.split()
        if len(parts) >= 3 and parts[1].isdigit() and parts[2] == "kB":
            return int(parts[1]) * 1024
        return None
    return None


def rss_bytes(group_id: int, proc_root: Path | None = None) -> int | None:
    """Sum VmRSS for processes whose process group is group_id.

    None when /proc cannot be read, including on Windows. Shared pages can
    be counted more than once. A process that disappears is skipped.
    """
    root = Path("/proc") if proc_root is None else proc_root
    if not root.is_dir() or not hasattr(os, "getpgid"):
        return None
    total = 0
    try:
        names = list(root.iterdir())
    except OSError:
        logger.exception("Could not read process memory.")
        return None
    for entry in names:
        if not entry.name.isdigit():
            continue
        try:
            group = os.getpgid(int(entry.name))
        except (ProcessLookupError, PermissionError, OSError):
            continue
        if group != group_id:
            continue
        try:
            text = (entry / "status").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rss = _vm_rss_bytes(text)
        if rss is None:
            continue
        total += rss
    return total


def memory_watcher(proc, proc_root: Path | None = None):
    """None, or a memory event. Quiet when memory cannot be measured."""
    pid = getattr(proc, "pid", None)
    if not pid:
        return None
    try:
        used = rss_bytes(pid, proc_root)
    except Exception:
        logger.exception("Could not read process memory.")
        return None
    if used is None:
        return None
    limit = config.JOB_MEMORY_LIMIT_MIB
    if used > limit * _MIB:
        return LimitEvent("memory", limit)
    return None


def workspace_watcher(job: dict):
    """None, or a workspace event. The limit is read on each call."""
    try:
        used = workspace_bytes(job)
    except OSError:
        return None
    limit = config.MAX_JOB_WORKSPACE_MIB
    if used > limit * _MIB:
        return LimitEvent("workspace", limit)
    return None


def limit_message(kind: str, limit_value: int) -> tuple[str, str]:
    """Error code and the sentence stored on the job."""
    if kind == "disk":
        return (
            "disk",
            "The job was stopped because less than "
            f"{limit_value} GiB was free on the data disk.",
        )
    if kind == "memory":
        return (
            "memory",
            f"The job exceeded the memory limit of {limit_value} MiB and was stopped.",
        )
    return (
        "workspace",
        f"The job exceeded its storage limit of {limit_value} MiB and was stopped.",
    )
