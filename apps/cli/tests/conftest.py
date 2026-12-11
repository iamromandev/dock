"""Guards for every CLI test: no real desktop notification is posted, and `dock status` reads no live machine state
(free memory, Docker, peers) unless a test passes its own lookups."""

import pytest
from hostkit import notify
from hostkit.host.runtime import Result

from src.commands import status


@pytest.fixture(autouse=True)
def notified(monkeypatch):
    """The (title, body) of every notification a test caused; the fake notifier reports it was not shown."""
    seen: list[tuple[str, str]] = []

    def record(title, body, **_):
        seen.append((title, body))
        return False

    monkeypatch.setattr(notify, "desktop", record)
    return seen


class _NoApps:
    def run(self, args: list[str]) -> Result:
        return Result(0, "")


@pytest.fixture(autouse=True)
def steady_status(monkeypatch):
    """`status.snapshot` with fixed lookups by default, so two runs print the same thing and no test needs Docker,
    the host tools or the network; lookups a test passes still win."""
    real = status.snapshot
    fixed = {
        "facts": lambda: {"gpu": {"kind": "none", "name": None, "memory_mb": None}, "memory_total_mb": 16384},
        "available": lambda: 8192,
        "healthy": lambda port, path: True,
        "runner": _NoApps(),
        "probe": lambda peer: False,
        "list_jobs": lambda store, **kw: [],
    }

    def snapshot(store, *, local, **seams):
        return real(store, local=local, **(fixed | seams))

    monkeypatch.setattr(status, "snapshot", snapshot)
