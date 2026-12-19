"""Child side of one job. The parent is the only writer of job status.

The child writes data/job-results/<job_id>.json and exits. It does not call
mark_finished, mark_failed, or append_log. Spawn imports this module in a
fresh interpreter, so a monkeypatch in the parent does not apply here. The
parent passes the data directory and the child points config at it.
"""

from __future__ import annotations

import json
import os
import signal
import traceback
from pathlib import Path

from .core.errors import TrajMapError

UNEXPECTED_MESSAGE = "Unexpected server error. Please try again later."
CRASH_MESSAGE = (
    "The job stopped unexpectedly. The file may be too large for the server's memory."
)


def apply_data_dir(data_dir: str) -> None:
    """Point this process at the data directory the parent is using."""
    from . import config

    root = Path(data_dir)
    config.DATA_DIR = root
    config.SESSIONS_DIR = root / "sessions"
    config.DB_PATH = root / "trajmap.db"


def write_result(path: Path, payload: dict) -> None:
    """Write the result atomically so the parent never reads a partial file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload), encoding="utf-8")
    temporary.replace(path)


def run_job_child(job: dict, result_path: str, data_dir: str) -> None:
    """Run one job and write its result. SIGINT is ignored so the parent decides."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    apply_data_dir(data_dir)
    from .core.dispatcher import run_job

    path = Path(result_path)
    try:
        result = run_job(job["function"], job["params"], job["session_id"], job["id"])
    except TrajMapError as exc:
        write_result(path, {"status": "failed", "kind": "trajmap", "error": str(exc)})
        return
    except Exception:
        write_result(path, {
            "status": "failed",
            "kind": "unexpected",
            "error": UNEXPECTED_MESSAGE,
            "traceback": traceback.format_exc(),
        })
        return
    write_result(path, {
        "status": "finished",
        "outputs": result.get("outputs", []),
        "metadata": result.get("metadata", {}),
    })


def run_render_child(payload: dict, result_path: str, data_dir: str) -> None:
    """Draw one revision and write a result file. The parent records the row."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    apply_data_dir(data_dir)
    from .core.dispatcher import draw_example_preview, draw_map_revision, draw_shift_revision

    path = Path(result_path)
    try:
        preview = payload.get("preview")
        if isinstance(preview, dict):
            result = draw_example_preview(
                preview.get("analysis"),
                preview.get("preview_id"),
                preview.get("revision"),
                preview.get("params") or {},
            )
        else:
            job = payload["job"]
            revision = payload["revision"]
            params = payload["params"]
            if job.get("function") == "matrix2map":
                result = draw_map_revision(job, revision, params)
            elif job.get("function") == "shift":
                result = draw_shift_revision(job, revision, params)
            else:
                raise TrajMapError("This job does not support rendering.")
    except TrajMapError as exc:
        write_result(path, {"status": "failed", "kind": "trajmap", "error": str(exc)})
        return
    except Exception:
        write_result(path, {
            "status": "failed",
            "kind": "unexpected",
            "error": UNEXPECTED_MESSAGE,
            "traceback": traceback.format_exc(),
        })
        return
    write_result(path, {
        "status": "finished",
        "outputs": result.get("outputs", []),
        "metadata": result.get("metadata", {}),
    })


def launch(runner, job: dict, result_path: str, data_dir: str) -> None:
    """Process target. On Linux, become a group leader, then ignore Ctrl+C.

    A TrajMapError keeps its own message. An ordinary exception becomes the
    generic failure and a traceback in the result file. os._exit and a kill
    skip this and leave no file.
    """
    if hasattr(os, "setsid"):
        try:
            os.setsid()
        except OSError:
            pass
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        runner(job, result_path, data_dir)
    except TrajMapError as exc:
        write_result(Path(result_path), {
            "status": "failed",
            "kind": "trajmap",
            "error": str(exc),
        })
    except Exception:
        write_result(Path(result_path), {
            "status": "failed",
            "kind": "unexpected",
            "error": UNEXPECTED_MESSAGE,
            "traceback": traceback.format_exc(),
        })
