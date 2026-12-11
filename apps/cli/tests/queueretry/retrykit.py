"""Helpers for the queue auto-retry tests: a store, the queue CLI with a fake sleep, and a scripted runner."""

import contextlib
import io
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from flowkit import GOOD, FakeStore, make_store
from hostkit.manifest import ManifestError
from hostkit.queue import Queue
from src.commands.queue import cmd_queue


class RetryStore(FakeStore):
    def resolve(self, name):
        for m in self.by_id.values():
            if m.command(name):
                return m, name
        raise ManifestError(f"unknown command '{name}'")


def new_store():
    store = make_store(Path(tempfile.mkdtemp(prefix="dock-qretry-")))
    store.__class__ = RetryStore
    return store


def flow_file(store) -> str:
    path = Path(store.home) / "f.flow.toml"
    path.write_text(GOOD, encoding="utf-8")
    return str(path)


def add_jobs(store, *names, retries=0):
    """Queue one command job per name (its args are just the name)."""
    q = Queue(store.home)
    for name in names:
        q.add([name], "/", None, None, retries=retries)
    return q


class Sleeps:
    """A fake sleep that records its waits; `during` runs once at the first wait (a job added, a Ctrl-C)."""

    def __init__(self, during=None):
        self.waits: list[float] = []
        self.during = during

    def __call__(self, seconds):
        self.waits.append(seconds)
        if self.during is not None and len(self.waits) == 1:
            self.during()


def scripted(*codes, **kw):
    """A runner: each call (in order) gives the next code in `codes`, then 0; the last output line is `boom`
    for a failure. The argv of every call is kept in `.calls`."""
    queue_of = list(codes)

    def run(argv, cwd, emit, on_start, **env):
        on_start(os.getpid())
        run.calls.append(argv)
        code = queue_of.pop(0) if queue_of else 0
        if isinstance(code, BaseException):
            raise code
        if code:
            emit("boom\n")
        return code

    run.calls = []
    return run


def call(store, args, **kw):
    out, err = io.StringIO(), io.StringIO()
    kw.setdefault("exe", "dock")
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cmd_queue(store, args, **kw)
    return code, out.getvalue(), err.getvalue()
