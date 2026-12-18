"""Stop a job process and, on Linux, every process it started.

The child calls setsid and becomes its own group leader. terminate_group
signals that group. Windows has no killpg, so the same function stops only
the child process. A group that does not exist yet uses that same fallback.
"""

from __future__ import annotations

import os
import signal


def terminate_group(proc, grace: float) -> None:
    """SIGTERM the group, wait, then SIGKILL the group.

    The second signal is sent even when the leader has already exited, so a
    descendant that ignored SIGTERM is still killed. grace is
    JOB_KILL_GRACE_SECONDS. A missing group stops the child on its own.
    """
    _signal_group(proc, hard=False)
    proc.join(grace)
    _signal_group(proc, hard=True)
    if proc.is_alive():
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
    if not proc.is_alive():
        return
    if hard:
        proc.kill()
    else:
        proc.terminate()
