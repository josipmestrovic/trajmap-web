"""Stop a job process and, on Linux, every process it started.

The child calls setsid and becomes its own group leader. terminate_group
signals that group. Windows has no killpg, so the same function stops only
the child process. A group that does not exist yet uses that same fallback.
"""

from __future__ import annotations

import os
import signal


def terminate_group(proc, grace: float) -> None:
    """SIGTERM, wait, then SIGKILL. Reap the child with join.

    grace is JOB_KILL_GRACE_SECONDS. ProcessLookupError means the group is
    already gone, so the child is stopped on its own.
    """
    _signal_group(proc, hard=False)
    proc.join(grace)
    if proc.is_alive():
        _signal_group(proc, hard=True)
        proc.join(grace)


def _signal_group(proc, *, hard: bool) -> None:
    if proc.pid and hasattr(os, "killpg"):
        # SIGKILL exists wherever killpg does. Windows never enters here.
        sig = signal.SIGKILL if hard else signal.SIGTERM
        try:
            os.killpg(proc.pid, sig)
            return
        except ProcessLookupError:
            pass
        except OSError:
            pass
    if hard:
        proc.kill()
    else:
        proc.terminate()
