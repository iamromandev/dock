"""Helpers for the queue notification tests: a store, queued command jobs and a scripted runner."""

import contextlib
import io
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from flowkit import make_store
from hostkit.queue import Queue
from src.commands.queue import cmd_queue


def new_store():
    return make_store(Path(tempfile.mkdtemp(prefix="dock-qnotify-")))


def add(store, *names):
    """Queue one command job per name (its args are just the name); the runner decides how each one ends."""
    q = Queue(store.home)
    for name in names:
        q.add([name], "/", None, None)
    return q


def scripted(**ends):
    """A runner: `name=code` ends the job whose last arg is name with that code, after it printed `name` plus the
    optional `name_says` line; a name given an exception instance raises it."""

    def run(argv, cwd, emit, on_start, **kw):
        on_start(os.getpid())
        what = ends.get(argv[-1], 0)
        if isinstance(what, BaseException):
            raise what
        if isinstance(what, tuple):
            what, says = what
            emit(says + "\n")
        return what

    return run


def call(store, args, out=None, **kw):
    out, err = out or io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cmd_queue(store, args, exe="dock", **kw)
    return code, out.getvalue(), err.getvalue()
