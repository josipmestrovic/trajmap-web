"""Stopping a job process group. The Windows path is the fallback."""

import os
import signal

import pytest


class _Proc:
    def __init__(self):
        self.pid = 4321
        self.alive = True
        self.calls = []
        self.joins = []

    def is_alive(self):
        return self.alive

    def join(self, timeout=None):
        self.joins.append(timeout)

    def terminate(self):
        self.calls.append("terminate")
        self.alive = False

    def kill(self):
        self.calls.append("kill")
        self.alive = False


def test_terminate_group_signals_the_group_then_kills_it(monkeypatch):
    import app.process_control as process_control
    from app.process_control import terminate_group

    sent = []

    def killpg(pid, sig):
        sent.append((pid, sig))

    monkeypatch.setattr(process_control.os, "killpg", killpg, raising=False)
    monkeypatch.setattr(process_control.signal, "SIGKILL", 9, raising=False)
    proc = _Proc()
    terminate_group(proc, 0.25)
    assert sent == [(4321, signal.SIGTERM), (4321, 9)]
    assert proc.calls == []
    assert proc.joins == [0.25, 0.25]


def test_terminate_group_falls_back_when_the_group_is_missing(monkeypatch):
    import app.process_control as process_control
    from app.process_control import terminate_group

    def killpg(_pid, _sig):
        raise ProcessLookupError

    monkeypatch.setattr(process_control.os, "killpg", killpg, raising=False)
    monkeypatch.setattr(process_control.signal, "SIGKILL", 9, raising=False)
    proc = _Proc()
    proc.terminate = lambda: proc.calls.append("terminate")
    proc.kill = lambda: proc.calls.append("kill")
    terminate_group(proc, 1)
    assert proc.calls == ["terminate", "kill"]
    assert proc.joins == [1, 1]


def test_terminate_group_kills_the_group_after_the_leader_exits(monkeypatch):
    import app.process_control as process_control
    from app.process_control import terminate_group

    sent = []
    proc = _Proc()

    def killpg(pid, sig):
        sent.append((pid, sig))
        if sig == signal.SIGTERM:
            proc.alive = False

    monkeypatch.setattr(process_control.os, "killpg", killpg, raising=False)
    monkeypatch.setattr(process_control.signal, "SIGKILL", 9, raising=False)
    terminate_group(proc, 0.25)
    assert sent == [(4321, signal.SIGTERM), (4321, 9)]
    assert proc.calls == []
    assert proc.joins == [0.25]


def test_launch_calls_setsid_before_the_runner(monkeypatch):
    import app.job_runner as job_runner

    order = []
    monkeypatch.setattr(job_runner.os, "setsid", lambda: order.append("setsid"), raising=False)

    def runner(*_args):
        order.append("runner")

    job_runner.launch(runner, {}, "unused", "unused")
    assert order == ["setsid", "runner"]


@pytest.mark.skipif(os.name == "nt", reason="process groups and /proc exist on Linux")
def test_a_grandchild_dies_with_the_group(tmp_path):
    import multiprocessing
    import sys
    import time
    from pathlib import Path

    from app.process_control import terminate_group

    tests_dir = str(Path(__file__).resolve().parent)
    if tests_dir not in sys.path:
        sys.path.insert(0, tests_dir)
    import worker_targets

    pid_file = tmp_path / "grandchild.pid"
    proc = multiprocessing.get_context("spawn").Process(
        target=worker_targets.lead_group, args=(str(pid_file),)
    )
    proc.start()
    grandchild = None
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not pid_file.is_file():
            time.sleep(0.05)
        assert pid_file.is_file()
        grandchild = int(pid_file.read_text(encoding="ascii"))
        terminate_group(proc, 1)
        gone = False
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                os.kill(grandchild, 0)
            except ProcessLookupError:
                gone = True
                break
            time.sleep(0.05)
        assert gone
        assert proc.is_alive() is False
    finally:
        if proc.is_alive():
            proc.kill()
            proc.join(2)
        if grandchild is not None:
            try:
                os.kill(grandchild, signal.SIGKILL)
            except OSError:
                pass
