"""Fixtures for the sender-side job tests: machines on loopback with real TLS (the rig is in tests/jobrig.py)."""

import pytest
from hostkit.mesh import identity as ident
from hostkit.store import Store
from jobrig import Rig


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
