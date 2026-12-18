"""Worker process: a FIFO loop that takes jobs from the database and runs them
through the dispatcher. Start it separately from the web process:
`python -m app.worker`.

On start, every job still marked running is marked interrupted and its
partial results are removed. A locked folder or result file is logged and
skipped, so it cannot stop the worker before the loop. Queued jobs stay
queued. A queued job whose expiry has passed is left queued and is not
started. There is no abort in the middle of a run: the run time limit is
far below the retention time. A running job that passes its expiry is stored
normally, and the result page shows expired. Cleanup never touches a running
job. The worker's cleanup deletes an expired job and its files. A running
job is not expired, so its files stay. Keep one worker.
Each job runs in a spawned child. This process is the only writer of job
status. The child writes data/job-results/<job_id>.json. A job that runs
longer than its timeout is stored as timeout and its partial results are
deleted. A limit hit while the child is still alive is resource_limit.
The workspace check, the free-disk check, and the Linux memory check run
unless a caller passes its own watchers. A memory check that cannot read
/proc is not an event. The kernel killing a child for memory is still a
crash, not resource_limit.
A child that has already exited keeps the result it wrote. Preprocess uses the longer timeout. A child that exits with no
result stays failed, with the memory message and error code crash. An
ordinary exception stays the generic message, and its traceback is logged
here. Both of those failures, and an expected TrajMapError, stay failed,
delete the job's partial results, and are written to the session log. The
TrajMapError text is what the user sees. If the partial folder cannot be
deleted, that message stays. A failed session log still deletes the folder.
A failed status write still deletes the folder.
On Ctrl+C or SIGTERM the current job's process group is stopped, then the
job is marked interrupted and is not put back on the queue. The child ignores Ctrl+C,
so the worker has to stop it. A SIGTERM that kills the child first, as a
process-group stop does, is the same shutdown, not the memory failure.
A stop that arrives after the child has written its result keeps that result.
Ctrl+C during the wait does the same when the child has already exited and
the result file is valid. A second worker exits
because this one holds an OS lock on data/worker.lock for its lifetime.
Cleanup runs at start and then on the cleanup interval. It deletes an
expired job and its files, an upload no job uses, and a session folder
with no job and no fresh file.
An error outside the child is logged, that job is failed if it is still
running, and the loop continues after a pause. Repeated errors wait longer,
up to about 30 seconds, and a stop is noticed within about a second.
Cleanup of one session never stops the rest.

The `if __name__ == "__main__":` guard below is required for spawn. Spawn
imports this module in the child, and without the guard the child would
start another worker loop.
"""

from __future__ import annotations

import json
import logging
import multiprocessing
import os
import shutil
import signal
import time
from pathlib import Path

from . import config, db, job_runner, jobs, limits_watch, process_control, retention, sessions
from .job_runner import CRASH_MESSAGE, UNEXPECTED_MESSAGE

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("trajmap.worker")

STOP_MESSAGE = "The server stopped while this job was running. Please run it again."
_stop_requested = False


def request_stop() -> None:
    """Ask the loop to stop after the current child has been interrupted."""
    global _stop_requested
    _stop_requested = True


def reset_stop() -> None:
    """Clear a stop request. Tests use this so one test does not stop the next."""
    global _stop_requested
    _stop_requested = False


def stop_requested() -> bool:
    return _stop_requested


def _on_sigterm(signum, frame) -> None:
    request_stop()


# Windows locks a byte range, and that lock is mandatory. The PID is written
# at the start of the file, so the locked byte is past it and stays readable.
_WINDOWS_LOCK_OFFSET = 4096


def _lock_file(handle) -> None:
    """Lock the open file, or raise OSError when another worker holds it.

    Linux flock covers the whole file and still allows a read. Windows locks
    one byte past the PID. Seeking there does not truncate. The PID is
    rewritten only after the lock is held.
    """
    if os.name == "nt":
        import msvcrt

        handle.seek(_WINDOWS_LOCK_OFFSET)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        return
    import fcntl

    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_file(handle) -> None:
    if os.name == "nt":
        import msvcrt

        handle.seek(_WINDOWS_LOCK_OFFSET)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        return
    import fcntl

    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def acquire_worker_lock(path: Path | None = None):
    """Hold data/worker.lock until release. None means another worker has it.

    Open with "a+" so a refused second worker does not erase the PID. The
    lock is taken before the file is truncated and the PID is written.
    Another process can read that PID while the lock is held.
    """
    lock_path = path or (config.DATA_DIR / "worker.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_path, "a+", encoding="utf-8")
    try:
        _lock_file(handle)
    except OSError:
        handle.close()
        return None
    handle.seek(0)
    handle.truncate()
    handle.write(f"{os.getpid()}\n")
    handle.flush()
    return handle


def release_worker_lock(handle) -> None:
    """Unlock and close. The OS also releases the lock when this process dies."""
    if handle is None:
        return
    try:
        _unlock_file(handle)
    finally:
        handle.close()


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
        if not path.is_file():
            continue
        try:
            path.unlink()
        except OSError:
            logger.exception("Could not delete leftover result %s.", path)


def _read_result(path: Path) -> dict | None:
    """The child's JSON object, or None when the file is missing or unusable."""
    if not path.is_file():
        return None
    payload = None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        payload = None
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.exception("Could not delete the result file %s.", path)
    if not isinstance(payload, dict):
        return None
    return payload


def _valid_result(path: Path) -> dict | None:
    """A finished or failed payload, or None. The file is left in place."""
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("status") == "finished" or payload.get("kind") in ("trajmap", "unexpected"):
        return payload
    return None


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
        logger.warning("Job %s failed: %s", job_id, message)
        _finish_failed(job, message)
        return
    if payload and payload.get("kind") == "unexpected":
        logger.error("Job %s failed:\n%s", job_id, payload.get("traceback") or "")
        _finish_failed(job, UNEXPECTED_MESSAGE)
        return
    logger.error("Job %s exited with code %s and no result.", job_id, exit_code)
    _finish_failed(job, CRASH_MESSAGE, error_code="crash")


def _delete_partial(job: dict, result_file: Path | None = None) -> None:
    """Remove leftover files. A delete error is logged and does not change the job."""
    folder = _partial_results_dir(job["session_id"], job["id"])
    if folder.is_dir():
        try:
            shutil.rmtree(folder)
        except OSError:
            logger.exception("Could not delete partial results for job %s.", job["id"])
    if result_file is None:
        return
    for path in (result_file, result_file.with_suffix(result_file.suffix + ".tmp")):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.exception("Could not delete %s.", path)


def _record_failure(
    job: dict,
    message: str,
    result_file: Path | None = None,
    *,
    status: str = jobs.STATUS_FAILED,
    error_code: str | None = None,
) -> None:
    """Save the message first. Deleting partial files still runs if that write fails.

    A log error is recorded and does not replace the message. A database error
    from mark_ended still deletes the folder, then the error propagates.
    status defaults to failed, so callers that do not pass one keep today's row.
    """
    try:
        jobs.mark_ended(job["id"], status, message, error_code)
        try:
            sessions.append_log(job["session_id"], {
                "job_id": job["id"], "function": job["function"], "params": job["params"],
                "status": status, "error": message,
            })
        except Exception:
            logger.exception("Could not write the session log for job %s.", job["id"])
    finally:
        _delete_partial(job, result_file)


def _finish_failed(
    job: dict,
    message: str,
    *,
    status: str = jobs.STATUS_FAILED,
    error_code: str | None = None,
) -> None:
    """Record a failed outcome, then drop partial files.

    A child with no result passes error code crash. An analysis error passes
    none. A log error or a delete error does not replace the stored message.
    """
    _record_failure(job, message, status=status, error_code=error_code)


def timeout_message(seconds: float) -> str:
    """Whole minutes, rounded up, at least one. One minute stays singular."""
    minutes = max(1, (int(seconds) + 59) // 60)
    unit = "minute" if minutes == 1 else "minutes"
    return f"The job took longer than {minutes} {unit} and was stopped."


def timeout_for(function: str) -> int:
    """Preprocess loads the whole trajectory, so it gets the longer limit."""
    if function == "preprocess":
        return config.PREPROCESS_TIMEOUT_SECONDS
    return config.JOB_TIMEOUT_SECONDS


def _stop_child(proc) -> None:
    """SIGTERM the group, wait the grace period, then SIGKILL the group.

    The second signal is sent even when the leader has already exited.
    """
    process_control.terminate_group(proc, config.JOB_KILL_GRACE_SECONDS)


def _wait_for_child(proc, timeout_seconds: float | None, watchers=()):
    """"finished", "timeout", "stopped", or a LimitEvent.

    join is sliced so a shutdown flag is noticed within about a second.
    Stop wins, then the time limit, then a watcher. A watcher that fires
    after the child has already exited is ignored.
    """
    deadline = None if timeout_seconds is None else time.monotonic() + timeout_seconds
    while proc.is_alive():
        if stop_requested():
            _stop_child(proc)
            return "stopped"
        if deadline is not None and time.monotonic() >= deadline:
            _stop_child(proc)
            return "timeout"
        event = _first_limit(watchers)
        if event is not None:
            if not proc.is_alive():
                return "finished"
            _stop_child(proc)
            return event
        remaining = 1.0 if deadline is None else deadline - time.monotonic()
        proc.join(min(1.0, max(remaining, 0.0)))
    return "finished"


def _first_limit(watchers):
    """The first watcher event, or None. A broken watcher is not an event."""
    for watcher in watchers:
        try:
            event = watcher()
        except Exception:
            logger.exception("A job limit check failed.")
            continue
        if event is not None:
            return event
    return None


def _fail_and_clean(
    job: dict,
    message: str,
    result_file: Path,
    *,
    status: str = jobs.STATUS_FAILED,
    error_code: str | None = None,
) -> None:
    """Save the timeout or stop, then drop partial files and the result file.

    Callers pass status timeout or interrupted. The default is failed.
    The child writes <job_id>.json.tmp before renaming it. A stop can leave
    that temporary file behind. A delete error does not replace the message.
    """
    _record_failure(job, message, result_file, status=status, error_code=error_code)
    logger.warning("Job %s %s: %s", job["id"], status, message)


def execute_job(
    job: dict,
    *,
    runner=None,
    timeout_seconds: float | None = None,
    watchers=None,
) -> None:
    """Run one job in a spawned child and record the result in this process.

    runner defaults to the production job. Tests pass an importable function.
    Spawn does not see a monkeypatch made in this process. The data directory
    is an argument so the child uses the same files. watchers default to the
    workspace check, the free-disk check, and the memory check. Tests pass
    their own tuple.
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
    if watchers is None:
        watchers = (
            lambda: limits_watch.workspace_watcher(job),
            limits_watch.disk_watcher,
            lambda: limits_watch.memory_watcher(proc),
        )
    try:
        outcome = _wait_for_child(proc, timeout_seconds, watchers)
    except KeyboardInterrupt:
        request_stop()
        if not proc.is_alive() and _valid_result(result_file) is not None:
            _record_result(job, _read_result(result_file), proc.exitcode)
        else:
            abandon_current_job(proc, job, result_file)
        raise
    # A finished child may coincide with the stop flag. Record its result.
    # Only a dead child with no result file is a shutdown.
    if outcome == "finished" and not result_file.is_file() and (
        stop_requested() or proc.exitcode == -signal.SIGTERM
    ):
        outcome = "stopped"
    if isinstance(outcome, limits_watch.LimitEvent):
        _code, message = limits_watch.limit_message(outcome.kind, outcome.limit_value)
        _fail_and_clean(
            job,
            message,
            result_file,
            status=jobs.STATUS_RESOURCE_LIMIT,
            error_code=_code,
        )
        return
    if outcome == "timeout":
        _fail_and_clean(
            job,
            timeout_message(timeout_seconds or 0),
            result_file,
            status=jobs.STATUS_TIMEOUT,
        )
        return
    if outcome == "stopped":
        abandon_current_job(proc, job, result_file)
        return
    _record_result(job, _read_result(result_file), proc.exitcode)


def abandon_current_job(proc, job: dict, result_file: Path) -> None:
    """Stop the child and mark the job interrupted. Shutdown and Ctrl+C use this.

    The worker does not queue the job again.
    """
    if proc.is_alive():
        _stop_child(proc)
    _fail_and_clean(job, STOP_MESSAGE, result_file, status=jobs.STATUS_INTERRUPTED)


def process_one(job: dict) -> None:
    execute_job(job, timeout_seconds=timeout_for(job["function"]))


def _partial_results_dir(session_id: str, job_id: str) -> Path:
    """results/<job_id>/ without creating it. job_results_dir would mkdir."""
    return config.SESSIONS_DIR / session_id / "results" / job_id


def recover_interrupted_jobs() -> None:
    """Mark jobs left running by a dead worker interrupted and delete their partial files.

    Queued jobs stay queued and run later. One locked directory or result
    file is logged and skipped. The other jobs are still interrupted, and
    this function returns.
    """
    clear_leftover_job_results()
    for job in jobs.interrupt_jobs_left_running():
        folder = _partial_results_dir(job["session_id"], job["id"])
        if folder.is_dir():
            try:
                shutil.rmtree(folder)
            except OSError:
                logger.exception("Could not delete partial results for job %s.", job["id"])
        logger.warning("Job %s was still running at startup and was interrupted.", job["id"])


_next_cleanup = 0.0
_error_streak = 0
_ERROR_BACKOFF_MAX_SECONDS = 30


def _sleep_until_stop(seconds: float) -> None:
    """Sleep in slices of about a second so a stop is not delayed."""
    deadline = time.monotonic() + seconds
    while not stop_requested():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(1.0, remaining))


def _error_backoff_seconds() -> float:
    """Poll interval, doubled for each repeated error, capped near 30 seconds."""
    delay = config.WORKER_POLL_INTERVAL_SECONDS * (2 ** max(_error_streak - 1, 0))
    return min(_ERROR_BACKOFF_MAX_SECONDS, delay)


def cleanup_if_due(force: bool = False) -> None:
    """Run cleanup when the interval has passed.

    run_cleanup deletes expired jobs, unused uploads, and empty sessions.
    A failure is logged and does not stop the worker, including the forced
    cleanup at startup.
    """
    global _next_cleanup
    now = time.monotonic()
    if not force and now < _next_cleanup:
        return
    try:
        retention.run_cleanup()
    except Exception:
        logger.exception("Cleanup failed.")
    _next_cleanup = time.monotonic() + config.CLEANUP_INTERVAL_MINUTES * 60


def _fail_if_still_running(job: dict | None) -> None:
    if job is None:
        return
    try:
        current = jobs.get_job(job["id"])
    except Exception:
        logger.exception("Could not read job %s after a worker error.", job["id"])
        return
    if current is None or current["status"] != "running":
        return
    try:
        jobs.mark_failed(job["id"], UNEXPECTED_MESSAGE)
    except Exception:
        logger.exception("Could not fail job %s.", job["id"])


def run_once() -> bool:
    """Claim and run one job. False when the queue is empty.

    An exception outside the child is logged. If that job is still running,
    it is failed. The worker then waits, longer after each repeated error,
    and a good iteration clears that wait. KeyboardInterrupt is not caught.
    """
    global _error_streak
    job = None
    try:
        cleanup_if_due()
        job = jobs.claim_next_job()
        if job is None:
            _error_streak = 0
            return False
        process_one(job)
        _error_streak = 0
    except KeyboardInterrupt:
        request_stop()
        raise
    except Exception:
        logger.exception("The worker failed outside the job process.")
        _fail_if_still_running(job)
        _error_streak += 1
        _sleep_until_stop(_error_backoff_seconds())
    return True


def run_forever() -> None:
    config.check_settings()
    db.init_db()
    lock = acquire_worker_lock()
    if lock is None:
        logger.error("Another worker is already running. This one will exit.")
        return
    try:
        _job_results_directory()
        recover_interrupted_jobs()
        cleanup_if_due(force=True)
        signal.signal(signal.SIGTERM, _on_sigterm)
        logger.info("Worker started, waiting for jobs...")
        while not stop_requested():
            try:
                if not run_once():
                    _sleep_until_stop(config.WORKER_POLL_INTERVAL_SECONDS)
            except KeyboardInterrupt:
                request_stop()
                break
    finally:
        release_worker_lock(lock)


if __name__ == "__main__":
    # Required for spawn on Windows. The child imports this module under
    # another name, so this block does not run there.
    multiprocessing.freeze_support()
    run_forever()
