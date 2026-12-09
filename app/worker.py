"""Worker process: a FIFO loop that takes jobs from the database and runs them
through the dispatcher. Start it separately from the web process:
`python -m app.worker`.

On start, every job still marked running is failed and its partial results
are removed. A restart means that job was interrupted. Keep one worker.
Each job runs in a spawned child. This process is the only writer of job
status. The child writes data/job-results/<job_id>.json.

The `if __name__ == "__main__":` guard below is required for spawn. Spawn
imports this module in the child, and without the guard the child would
start another worker loop.
"""

from __future__ import annotations

import json
import logging
import multiprocessing
import shutil
import time
from pathlib import Path

from . import config, db, job_runner, jobs, sessions
from .job_runner import UNEXPECTED_MESSAGE

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("trajmap.worker")


def _job_results_directory() -> Path:
    """data/job-results/, created on worker start and before a job runs."""
    directory = config.DATA_DIR / "job-results"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def clear_leftover_job_results() -> None:
    """Delete result JSON left behind by a child that did not get to be read."""
    directory = config.DATA_DIR / "job-results"
    if not directory.is_dir():
        return
    for path in directory.iterdir():
        if path.is_file():
            path.unlink()


def _read_result(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    finally:
        path.unlink(missing_ok=True)


def _record_result(job: dict, payload: dict | None, exit_code: int | None) -> None:
    """Write the job row from the child's file. The child never touches the row."""
    job_id = job["id"]
    session_id = job["session_id"]
    if payload and payload.get("status") == "finished":
        outputs = payload.get("outputs") or []
        jobs.mark_finished(job_id, outputs, payload.get("metadata") or {})
        sessions.append_log(session_id, {
            "job_id": job_id, "function": job["function"], "params": job["params"],
            "status": "finished", "outputs": outputs,
        })
        logger.info("Job %s finished.", job_id)
        return
    if payload and payload.get("kind") == "trajmap":
        message = str(payload.get("error") or "")
        jobs.mark_failed(job_id, message)
        sessions.append_log(session_id, {
            "job_id": job_id, "function": job["function"], "params": job["params"],
            "status": "failed", "error": message,
        })
        logger.warning("Job %s failed: %s", job_id, message)
        return
    if payload and payload.get("kind") == "unexpected":
        logger.error("Job %s failed:\n%s", job_id, payload.get("traceback") or "")
        jobs.mark_failed(job_id, UNEXPECTED_MESSAGE)
        return
    logger.error("Job %s exited with code %s and no result.", job_id, exit_code)
    jobs.mark_failed(job_id, UNEXPECTED_MESSAGE)


def _wait_for_child(proc, timeout_seconds: float | None) -> bool:
    """Wait until the child exits. True means it finished. A limit comes later."""
    proc.join()
    return True


def execute_job(job: dict, *, runner=None, timeout_seconds: float | None = None) -> None:
    """Run one job in a spawned child and record the result in this process.

    runner defaults to the production job. Tests pass an importable function.
    Spawn does not see a monkeypatch made in this process. The data directory
    is an argument so the child uses the same files.
    """
    job_id = job["id"]
    logger.info("Starting job %s (%s) for session %s", job_id, job["function"], job["session_id"])
    result_file = _job_results_directory() / f"{job_id}.json"
    target = runner or job_runner.run_job_child
    context = multiprocessing.get_context("spawn")
    proc = context.Process(
        target=job_runner.launch,
        args=(target, job, str(result_file), str(config.DATA_DIR)),
    )
    proc.start()
    _wait_for_child(proc, timeout_seconds)
    _record_result(job, _read_result(result_file), proc.exitcode)


def process_one(job: dict) -> None:
    execute_job(job)


def _partial_results_dir(session_id: str, job_id: str) -> Path:
    """results/<job_id>/ without creating it. job_results_dir would mkdir."""
    return config.SESSIONS_DIR / session_id / "results" / job_id


def recover_interrupted_jobs() -> None:
    """Fail jobs left running by a dead worker and delete their partial files."""
    clear_leftover_job_results()
    for job in jobs.fail_jobs_left_running():
        folder = _partial_results_dir(job["session_id"], job["id"])
        if folder.is_dir():
            shutil.rmtree(folder)
        logger.warning("Job %s was still running at startup and was failed.", job["id"])


def run_forever() -> None:
    db.init_db()
    _job_results_directory()
    recover_interrupted_jobs()
    logger.info("Worker started, waiting for jobs...")
    while True:
        job = jobs.claim_next_job()
        if job is None:
            time.sleep(config.WORKER_POLL_INTERVAL_SECONDS)
            continue
        process_one(job)


if __name__ == "__main__":
    # Required for spawn on Windows. The child imports this module under
    # another name, so this block does not run there.
    multiprocessing.freeze_support()
    run_forever()
