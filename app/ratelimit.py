"""In-memory counter of failed token lookups.

The counter lives in one web process. That is correct only while gunicorn
runs one process (workers = 1) with threads. It resets when that process
restarts. If workers is raised above 1, or nginx limit_req is added, this
must move to SQLite or nginx first.

MAX_TRACKED_KEYS bounds the map. A new address past that cap replaces the
address whose newest failure is oldest, so a rotating set of addresses can
stay under the cap.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque

MAX_TRACKED_KEYS = 1024


class SlidingWindow:
    """Failed events per key. The limit and the window are arguments, not state.

    Pass them on every call so a changed setting applies to the next request.
    clock is replaceable in tests. The default is time.monotonic.
    """

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._lock = threading.Lock()
        self._events: dict[str, deque[float]] = {}

    def check(self, key: str, max_events: int, window_seconds: float) -> tuple[bool, int]:
        """Return whether this key is blocked, and the whole seconds to wait.

        retry_after is 0 when the key is not blocked. Otherwise it is the
        time until the oldest counted failure leaves the window, rounded up,
        and at least 1.
        """
        with self._lock:
            now = self.clock()
            self._prune(now, window_seconds)
            events = self._events.get(key)
            if not events or len(events) < max_events:
                return False, 0
            remaining = events[0] + window_seconds - now
            return True, max(1, math.ceil(remaining))

    def record(self, key: str, window_seconds: float) -> None:
        """Count one failure for this key, after dropping events outside the window."""
        with self._lock:
            now = self.clock()
            self._prune(now, window_seconds)
            if key not in self._events and len(self._events) >= MAX_TRACKED_KEYS:
                stalest = min(self._events, key=lambda name: self._events[name][-1])
                del self._events[stalest]
            self._events.setdefault(key, deque()).append(now)

    def _prune(self, now: float, window_seconds: float) -> None:
        empty = []
        for name, events in self._events.items():
            while events and events[0] + window_seconds <= now:
                events.popleft()
            if not events:
                empty.append(name)
        for name in empty:
            del self._events[name]
