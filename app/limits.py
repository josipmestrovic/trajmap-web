"""Read-only view of the limits the app can show.

Nothing here enforces a limit. File size is enforced on upload.
The file count and the total input size are enforced when a job is submitted.
The average cap is enforced when a job is submitted and again in the worker.
TRAJMAP_MAX_TICKS is not included. Explicit map tick steps are checked
on the map job, not on the shift graph.
"""

from . import config
from .core.dispatcher import FUNCTION_NAMES


def analysis_names() -> list[str]:
    """Public analyses, in a stable order. validate_csv is an internal job."""
    return sorted(FUNCTION_NAMES - {"validate_csv"})


def _whole_minutes(seconds: int) -> int:
    """Round up to at least one minute, the same way the worker's timeout text does."""
    return max(1, (int(seconds) + 59) // 60)


def current_limits() -> dict:
    """Numbers for GET /api/limits. Attributes are read on each call."""
    runs = {}
    for name in analysis_names():
        seconds = (
            config.PREPROCESS_TIMEOUT_SECONDS
            if name == "preprocess"
            else config.JOB_TIMEOUT_SECONDS
        )
        runs[name] = _whole_minutes(seconds)
    return {
        "max_file_mib": config.MAX_FILE_MIB,
        "max_job_input_mib": config.MAX_JOB_INPUT_MIB,
        "max_files_per_job": config.MAX_FILES_PER_JOB,
        "max_average_matrices": config.MAX_AVERAGE_MATRICES,
        "retention_days": config.SESSION_RETENTION_DAYS,
        "max_run_minutes": runs,
    }
