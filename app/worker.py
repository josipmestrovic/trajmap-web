"""Worker process: a FIFO loop that takes jobs from the database and runs them
through the dispatcher. Start it separately from the web process:
`python -m app.worker`.

On start, every job still marked running is failed and its partial results
are removed. A restart means that job was interrupted. Keep one worker.
"""

from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path

from . import config, db, jobs, sessions
from .core.dispatcher import run_job
from .core.errors import TrajMapError

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("trajmap.worker")


def process_one(job: dict) -> None:
    job_id = job["id"]
    session_id = job["session_id"]
    logger.info("Starting job %s (%s) for session %s", job_id, job["function"], session_id)
    try:
        result = run_job(job["function"], job["params"], session_id, job_id)
        jobs.mark_finished(job_id, result.get("outputs", []), result.get("metadata", {}))
        sessions.append_log(session_id, {
            "job_id": job_id, "function": job["function"], "params": job["params"],
            "status": "finished", "outputs": result.get("outputs", []),
        })
        logger.info("Job %s finished.", job_id)
    except TrajMapError as exc:
        jobs.mark_failed(job_id, str(exc))
        sessions.append_log(session_id, {
            "job_id": job_id, "function": job["function"], "params": job["params"],
            "status": "failed", "error": str(exc),
        })
        logger.warning("Job %s failed: %s", job_id, exc)
    except Exception as exc:  # unexpected; the user gets a generic message, the log keeps the traceback
        jobs.mark_failed(job_id, "Unexpected server error. Please try again later.")
        logger.exception("Unexpected error in job %s: %s", job_id, exc)


def _partial_results_dir(session_id: str, job_id: str) -> Path:
    """results/<job_id>/ without creating it. job_results_dir would mkdir."""
    return config.SESSIONS_DIR / session_id / "results" / job_id


def recover_interrupted_jobs() -> None:
    """Fail jobs left running by a dead worker and delete their partial files."""
    for job in jobs.fail_jobs_left_running():
        folder = _partial_results_dir(job["session_id"], job["id"])
        if folder.is_dir():
            shutil.rmtree(folder)
        logger.warning("Job %s was still running at startup and was failed.", job["id"])


def run_forever() -> None:
    db.init_db()
    recover_interrupted_jobs()
    logger.info("Worker started, waiting for jobs...")
    while True:
        job = jobs.claim_next_job()
        if job is None:
            time.sleep(config.WORKER_POLL_INTERVAL_SECONDS)
            continue
        process_one(job)


if __name__ == "__main__":
    run_forever()
