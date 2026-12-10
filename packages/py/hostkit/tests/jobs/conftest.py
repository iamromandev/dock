"""Fixtures for the mesh job tests: a job store with a fake clock, and machines on loopback with real TLS."""

import pytest
from hostkit.mesh import identity as ident
from hostkit.mesh.jobs import JobStore
from hostkit.store import Store

from jobdata import INSTALLED
from jobrig import Rig


class Clock:
    def __init__(self, now: float = 1_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "home", notice=lambda _m: None)


@pytest.fixture
def jobstore(tmp_path, clock):
    return JobStore(tmp_path / "jobs", installed=lambda: dict(INSTALLED), clock=clock)


@pytest.fixture
def make_machine(tmp_path):
    def make(name: str):
        s = Store(tmp_path / name, notice=lambda _m: None)
        return s, ident.load_or_create(s, name=name)

    return make


@pytest.fixture
def rig(make_machine):
    r = Rig(make_machine)
    yield r
    r.close()
