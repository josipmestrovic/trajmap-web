"""Importable child targets for the worker tests.

pytest does not collect this module. Spawn imports it by name, so a
monkeypatch in the parent does not apply. Nothing here is a production
job name.
"""

import os
import signal
import time
from pathlib import Path


def lead_group(path: str) -> None:
    """Become a group leader and fork a sleeper that ignores SIGTERM.

    Spawn can import this. The sleeper stays until the group is SIGKILLed.
    """
    os.setsid()
    child = os.fork()
    if child == 0:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        time.sleep(30)
        os._exit(0)
    Path(path).write_text(str(child), encoding="ascii")
    time.sleep(30)


def _ignore_interrupt() -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)


def sleep_past_timeout(job: dict, result_path: str, data_dir: str) -> None:
    """Write a partial file, then sleep longer than the test timeout."""
    _ignore_interrupt()
    folder = Path(data_dir) / "sessions" / job["session_id"] / "results" / job["id"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "partial.txt").write_text("partial", encoding="utf-8")
    time.sleep(30)


def hold_memory(job: dict, result_path: str, data_dir: str) -> None:
    """Keep a few megabytes, then sleep so a memory check can see them."""
    _ignore_interrupt()
    _write_partial(job, data_dir)
    held = bytearray(8 * 1024 * 1024)
    held[0] = 1
    time.sleep(30)


def finish_ok(job: dict, result_path: str, data_dir: str) -> None:
    """Write a finished result and return."""
    _ignore_interrupt()
    from app.job_runner import write_result

    write_result(Path(result_path), {"status": "finished", "outputs": ["ok.csv"], "metadata": {}})


def _write_partial(job: dict, data_dir: str) -> None:
    folder = Path(data_dir) / "sessions" / job["session_id"] / "results" / job["id"]
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "partial.txt").write_text("partial", encoding="utf-8")


def exit_hard(job: dict, result_path: str, data_dir: str) -> None:
    """Write a partial file, leave no result, and exit non-zero."""
    _ignore_interrupt()
    _write_partial(job, data_dir)
    os._exit(1)


def raise_trajmap(job: dict, result_path: str, data_dir: str) -> None:
    """Write a partial file, then raise the readable molecule error."""
    _ignore_interrupt()
    _write_partial(job, data_dir)
    from app.core.errors import TrajMapError

    raise TrajMapError("The file has no protein atoms. Check the molecule type.")


def raise_error(job: dict, result_path: str, data_dir: str) -> None:
    """Write a partial file, then raise. The parent records a traceback."""
    _ignore_interrupt()
    _write_partial(job, data_dir)
    raise RuntimeError("boom from the child")
