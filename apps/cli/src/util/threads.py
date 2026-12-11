"""Small thread helpers shared by the read-only commands (status, doctor)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import Future


def spawn(fn: Callable, *args, **kwargs) -> Future:
    """`fn(*args, **kwargs)` on a daemon thread of its own: it never waits for a free worker, and a hung socket does
    not hold the process at exit."""
    done: Future = Future()

    def run() -> None:
        try:
            done.set_result(fn(*args, **kwargs))
        except BaseException as e:  # reported through the future
            done.set_exception(e)

    threading.Thread(target=run, daemon=True).start()
    return done
