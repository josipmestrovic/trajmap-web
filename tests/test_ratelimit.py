"""Lookup rate limit. The clock is fake. No sleeps."""

import threading

from app.ratelimit import MAX_TRACKED_KEYS, SlidingWindow


def _window(now):
    return SlidingWindow(clock=lambda: now["t"])


def test_the_window_allows_up_to_max_then_blocks():
    now = {"t": 0.0}
    window = _window(now)
    for _ in range(3):
        assert window.check("a", 3, 60) == (False, 0)
        window.record("a", 60)
    assert window.check("a", 3, 60)[0] is True


def test_retry_after_rounds_up_and_is_at_least_one():
    now = {"t": 0.0}
    window = _window(now)
    window.record("a", 60)
    blocked, retry = window.check("a", 1, 60)
    assert blocked is True
    assert retry == 60
    now["t"] = 59.2
    blocked, retry = window.check("a", 1, 60)
    assert blocked is True
    assert retry == 1


def test_failures_leave_the_window_when_the_clock_moves():
    now = {"t": 0.0}
    window = _window(now)
    window.record("a", 60)
    now["t"] = 60.0
    assert window.check("a", 1, 60) == (False, 0)


def test_keys_are_independent():
    now = {"t": 0.0}
    window = _window(now)
    window.record("a", 60)
    assert window.check("a", 1, 60)[0] is True
    assert window.check("b", 1, 60) == (False, 0)


def test_idle_keys_are_pruned():
    now = {"t": 0.0}
    window = _window(now)
    window.record("idle", 10)
    now["t"] = 10.0
    window.check("other", 5, 10)
    assert "idle" not in window._events


def test_the_key_cap_stops_the_map_growing():
    now = {"t": 0.0}
    window = _window(now)
    window.record("old", 100)
    now["t"] = 1.0
    for index in range(MAX_TRACKED_KEYS - 1):
        window.record(f"k{index}", 100)
    now["t"] = 2.0
    window.record("new", 100)
    assert len(window._events) == MAX_TRACKED_KEYS
    assert "new" in window._events
    assert "old" not in window._events


def test_a_changed_max_or_window_applies_on_the_next_call():
    now = {"t": 0.0}
    window = _window(now)
    for _ in range(3):
        window.record("a", 100)
    assert window.check("a", 5, 100) == (False, 0)
    assert window.check("a", 3, 100)[0] is True
    now["t"] = 50.0
    assert window.check("a", 3, 40) == (False, 0)


def test_concurrent_records_keep_every_event():
    window = SlidingWindow(clock=lambda: 0.0)

    def work():
        for _ in range(10):
            window.record("a", 60)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(window._events["a"]) == 80
