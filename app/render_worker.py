"""One render at a time, in a process of its own.

The job worker is not involved. This process holds data/render-worker.lock.
It does not write the session log. A render left running at startup is
failed and its revision folder is removed. An example preview is drawn
under data/sample-previews/ and does not use a job workspace check.
"""

from __future__ import annotations

import logging
import multiprocessing
import os
import shutil
import signal
import time
from pathlib import Path

from . import config, job_runner, jobs, limits_watch, renders
from .job_runner import UNEXPECTED_MESSAGE

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("trajmap.render_worker")

RENDER_POLL_SECONDS = 0.5
_ERROR_BACKOFF_MAX_SECONDS = 30
_error_streak = 0

CRASH_MESSAGE = (
    "The render stopped unexpectedly. The file may be too large for the server's memory."
)
STOP_MESSAGE = "The server stopped while this render was running. Please run it again."


def _render_timeout_message(seconds: float) -> str:
    minutes = max(1, (int(seconds) + 59) // 60)
    unit = "minute" if minutes == 1 else "minutes"
    return f"The render took longer than {minutes} {unit} and was stopped."


def _limit_text(kind: str, limit_value: int) -> str:
    if kind == "disk":
        return (
            "The render was stopped because less than "
            f"{limit_value} GiB was free on the data disk."
        )
    if kind == "memory":
        return f"The render exceeded the memory limit of {limit_value} MiB and was stopped."
    return f"The render exceeded its storage limit of {limit_value} MiB and was stopped."


def _results_directory() -> Path:
    directory = config.DATA_DIR / "render-results"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _revision_folder(session_id: str, job_id: str, revision) -> Path:
    return (
        config.SESSIONS_DIR / session_id / "results" / job_id / "render" / str(revision)
    )


def _preview_folder(preview_id: str, analysis: str, revision) -> Path:
    from .core.dispatcher import preview_revision_dir

    return preview_revision_dir(preview_id, analysis, revision)


def _is_preview(render: dict) -> bool:
    return (
        not render.get("job_id")
        and bool(render.get("example_key"))
        and bool(render.get("preview_id"))
    )


def _remove_tree(folder: Path) -> None:
    if not folder.is_dir():
        return
    try:
        shutil.rmtree(folder)
    except OSError:
        logger.exception("Could not delete %s.", folder)


def _rmdir_if_empty(folder: Path) -> None:
    try:
        os.rmdir(folder)
    except OSError:
        pass


def _cleanup_revision(session_id: str, job_id: str, revision) -> None:
    """Delete one revision folder, then an empty render directory.

    If the job row is already gone, also remove an empty results/<job_id>/.
    A delete error is logged and does not change the stored message.
    """
    folder = _revision_folder(session_id, job_id, revision)
    _remove_tree(folder)
    _rmdir_if_empty(folder.parent)
    if jobs.get_job(job_id) is None:
        _rmdir_if_empty(folder.parent.parent)


def _cleanup_preview_revision(preview_id: str, analysis: str, revision) -> None:
    """Delete one preview revision folder, then empty parent folders."""
    folder = _preview_folder(preview_id, analysis, revision)
    _remove_tree(folder)
    _rmdir_if_empty(folder.parent)
    _rmdir_if_empty(folder.parent.parent)


def _fail(render_id: int, message: str) -> None:
    try:
        renders.mark_render_failed(render_id, message)
    except Exception:
        logger.exception("Could not record render %s as failed.", render_id)


def execute_render(
    render: dict,
    *,
    runner=None,
    timeout_seconds: float | None = None,
    watchers=None,
) -> None:
    """Draw one claimed render. A missing job does not start a child."""
    from . import worker

    preview = _is_preview(render)
    job = None
    session_id = None
    job_id = None
    if preview:
        revision = render["revision"]
        payload = {
            "preview": {
                "analysis": render["example_key"],
                "preview_id": render["preview_id"],
                "revision": revision,
                "params": render.get("params") or {},
            }
        }
    else:
        job = jobs.get_job(render["job_id"])
        if job is None:
            return
        session_id = job["session_id"]
        job_id = job["id"]
        revision = render["revision"]
        payload = {"job": job, "revision": revision, "params": render.get("params") or {}}
    result_file = _results_directory() / f"{render['id']}.json"
    target = runner or job_runner.run_render_child
    if timeout_seconds is None:
        timeout_seconds = float(config.JOB_TIMEOUT_SECONDS)
    context = multiprocessing.get_context("spawn")
    proc = context.Process(
        target=job_runner.launch,
        args=(target, payload, str(result_file), str(config.DATA_DIR)),
    )
    proc.start()
    if watchers is None:
        if preview:
            watchers = (
                limits_watch.disk_watcher,
                lambda: limits_watch.memory_watcher(proc),
            )
        else:
            watchers = (
                lambda: limits_watch.workspace_watcher(job),
                limits_watch.disk_watcher,
                lambda: limits_watch.memory_watcher(proc),
            )
    drop_own = True
    previous = None
    interrupted = False
    try:
        try:
            outcome = worker._wait_for_child(proc, timeout_seconds, watchers)
        except KeyboardInterrupt:
            worker.request_stop()
            interrupted = True
            kept = worker._valid_result(result_file)
            if kept is not None and kept.get("status") == "finished" and not proc.is_alive():
                outcome = "finished"
            else:
                worker._stop_child(proc)
                outcome = "stopped"
        if outcome == "finished" and not result_file.is_file() and (
            worker.stop_requested() or proc.exitcode == -signal.SIGTERM
        ):
            outcome = "stopped"
        kept = worker._valid_result(result_file)
        if outcome == "stopped" and kept is not None and kept.get("status") == "finished":
            outcome = "finished"
        payload_out = worker._read_result(result_file) if outcome == "finished" else None
        if isinstance(outcome, limits_watch.LimitEvent):
            _fail(render["id"], _limit_text(outcome.kind, outcome.limit_value))
            logger.warning("Render %s stopped: limit %s.", render["id"], outcome.kind)
        elif outcome == "timeout":
            _fail(render["id"], _render_timeout_message(timeout_seconds))
            logger.warning("Render %s timed out.", render["id"])
        elif outcome == "stopped":
            _fail(render["id"], STOP_MESSAGE)
            logger.warning("Render %s was stopped.", render["id"])
        elif payload_out and payload_out.get("status") == "finished":
            result = renders.mark_render_finished(
                render["id"], payload_out.get("outputs") or []
            )
            if result.get("status") == renders.STATUS_FINISHED:
                drop_own = False
                previous = result.get("previous_revision")
                logger.info("Render %s finished as revision %s.", render["id"], revision)
            else:
                logger.info("Render %s ended as %s.", render["id"], result.get("status"))
        elif payload_out and payload_out.get("kind") == "trajmap":
            message = str(payload_out.get("error") or "")
            _fail(render["id"], message)
            logger.warning("Render %s failed: %s", render["id"], message)
        elif payload_out and payload_out.get("kind") == "unexpected":
            logger.error(
                "Render %s failed:\n%s", render["id"], payload_out.get("traceback") or ""
            )
            _fail(render["id"], UNEXPECTED_MESSAGE)
        else:
            logger.error(
                "Render %s exited with code %s and no result.", render["id"], proc.exitcode
            )
            _fail(render["id"], CRASH_MESSAGE)
        if interrupted:
            raise KeyboardInterrupt
    finally:
        if drop_own:
            if preview:
                _cleanup_preview_revision(
                    render["preview_id"], render["example_key"], revision
                )
            else:
                _cleanup_revision(session_id, job_id, revision)
        elif previous is not None:
            if preview:
                _cleanup_preview_revision(
                    render["preview_id"], render["example_key"], previous
                )
            else:
                _remove_tree(_revision_folder(session_id, job_id, previous))
                _rmdir_if_empty(_revision_folder(session_id, job_id, previous).parent)
        for path in (result_file, result_file.with_suffix(result_file.suffix + ".tmp")):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.exception("Could not delete %s.", path)


def _sleep_until_stop(seconds: float) -> None:
    from . import worker

    deadline = time.monotonic() + seconds
    while not worker.stop_requested():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(0.5, remaining))


def _error_backoff_seconds() -> float:
    delay = RENDER_POLL_SECONDS * (2 ** max(_error_streak - 1, 0))
    return min(_ERROR_BACKOFF_MAX_SECONDS, delay)


def clear_leftover_render_results() -> None:
    """Delete handoff files left from a render that was not recorded."""
    directory = config.DATA_DIR / "render-results"
    if not directory.is_dir():
        return
    for path in directory.iterdir():
        if not path.is_file():
            continue
        try:
            path.unlink()
        except OSError:
            logger.exception("Could not delete leftover result %s.", path)


def recover_partial_folders() -> None:
    """Fail renders left running and delete their revision folders.

    A render whose job is already gone is skipped. The row is already failed.
    """
    for item in renders.recover_running_renders():
        job_id = item.get("job_id")
        if not job_id:
            preview_id = item.get("preview_id")
            analysis = item.get("example_key")
            if preview_id and analysis:
                _cleanup_preview_revision(preview_id, analysis, item["revision"])
                logger.warning(
                    "Render %s was still running at startup and was failed.", item["id"]
                )
            continue
        job = jobs.get_job(job_id)
        if job is None:
            continue
        _cleanup_revision(job["session_id"], job_id, item["revision"])
        logger.warning("Render %s was still running at startup and was failed.", item["id"])


def run_once(*, runner=None, timeout_seconds: float | None = None, watchers=None) -> bool:
    """Claim and run one render. False when the queue is empty.

    An error outside the child fails that render and waits, longer each time.
    """
    global _error_streak
    from . import worker

    render = None
    try:
        render = renders.claim_next_render()
        if render is None:
            _error_streak = 0
            return False
        if not _is_preview(render) and jobs.get_job(render["job_id"]) is None:
            _error_streak = 0
            return True
        execute_render(
            render, runner=runner, timeout_seconds=timeout_seconds, watchers=watchers
        )
        _error_streak = 0
    except KeyboardInterrupt:
        worker.request_stop()
        raise
    except Exception:
        logger.exception("The render worker failed outside the child.")
        if render is not None:
            _fail(render["id"], UNEXPECTED_MESSAGE)
        _error_streak += 1
        _sleep_until_stop(_error_backoff_seconds())
    return True


def run_forever() -> None:
    """Claim renders until a stop signal. A second process exits at once."""
    from . import db, worker

    config.check_settings()
    db.init_db()
    lock = worker.acquire_worker_lock(config.DATA_DIR / "render-worker.lock")
    if lock is None:
        logger.error("Another render worker is already running. This one will exit.")
        return
    try:
        clear_leftover_render_results()
        recover_partial_folders()
        signal.signal(signal.SIGTERM, worker._on_sigterm)
        logger.info("Render worker started, waiting for renders...")
        while not worker.stop_requested():
            try:
                if not run_once():
                    _sleep_until_stop(RENDER_POLL_SECONDS)
            except KeyboardInterrupt:
                worker.request_stop()
                break
    finally:
        worker.release_worker_lock(lock)


if __name__ == "__main__":
    multiprocessing.freeze_support()
    run_forever()
