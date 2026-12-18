"""Limits checked while a job runs. A hit is a reason to stop that job.

Watchers return None or a LimitEvent. A watcher that cannot measure returns
None. The worker stores resource_limit only when the child is still alive.
"""

from __future__ import annotations


class LimitEvent:
    """One limit that was crossed. limit_value is MiB, or GiB for disk."""

    def __init__(self, kind: str, limit_value: int):
        self.kind = kind
        self.limit_value = int(limit_value)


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
