"""Helpers for the schedule agent tests: a clock the test moves, a ticker it steps, and one agent check."""

import contextlib
import io
import json
import os
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "tests" / "queueretry"))

from hostkit.queue import Queue
from hostkit.schedule import Schedules
from hostkit.timing import Timing
from src.commands import schedule as schedule_cmd

EVERY = Timing("every", seconds=300)
START = 1_000_000.0


class Clock:
    def __init__(self, now=START):
        self.now = now

    def __call__(self):
        return self.now


class Ticks:
    """The ticker's wait: each step() lets one tick run and returns when it is done."""

    def __init__(self):
        self.go, self.done = threading.Semaphore(0), threading.Semaphore(0)
        self.ran = False
        self.thread = None

    def __call__(self, stop):
        self.thread = threading.current_thread()
        if self.ran:
            self.done.release()
        while not stop.is_set():
            if self.go.acquire(timeout=0.01):
                self.ran = True
                return False
        return True

    def step(self):
        self.go.release()
        assert self.done.acquire(timeout=10), "the tick did not run"


def switch_on(store, now=START, **env):
    """The agent as on, with saved settings, without launchd."""
    schedules = Schedules(store.home)
    schedules.switch_on(Queue(store.home), "dock", now)
    (schedules.root / "env.json").write_text(json.dumps(env))
    return schedules


def add(store, *args, timing=EVERY, now=START, **kw):
    """A saved command schedule; its id."""
    return Schedules(store.home).add(timing, list(args) or ["news"], "/", None, None, now=now, **kw).id


def captured(run, *args, **kw):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = run(*args, **kw)
    return code, out.getvalue(), err.getvalue()


def check(store, clock, **kw):
    """One check of the agent: (exit code, stdout, stderr)."""
    kw.setdefault("exe", "dock")
    kw.setdefault("wait", Ticks())
    kw.setdefault("sleep", lambda _: None)
    return captured(schedule_cmd.check, store, clock=clock, **kw)


def jobs(store):
    return [(j.schedule, j.status) for j in Queue(store.home).jobs()]


def script(folder, text):
    """An executable to run in place of dock."""
    path = Path(folder) / "fake-dock"
    path.write_text(text)
    os.chmod(path, 0o700)
    return str(path)


class Launchctl:
    """A fake launchctl for one agent; `on_bootout` is what the running agent does when it is told to stop."""

    def __init__(self):
        self.loaded = False
        self.on_bootout = lambda: None
        self.refuses = None

    def __call__(self, argv, timeout):
        verb = argv[1]
        if verb == "print":
            return (0, "") if self.loaded else (113, "")
        if verb == "bootstrap" and self.refuses is not None:
            return 5, self.refuses
        if verb == "bootout":
            self.on_bootout()
        self.loaded = verb == "bootstrap"
        return 0, ""
