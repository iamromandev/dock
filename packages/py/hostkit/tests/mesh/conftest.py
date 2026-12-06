"""Fixtures for the mesh tests: each machine is a Store in its own temp home, with its own identity."""

import pytest
from hostkit.mesh import identity as ident
from hostkit.store import Store


@pytest.fixture
def make_machine(tmp_path):
    def make(name: str, home: str | None = None):
        store = Store(tmp_path / (home or name), notice=lambda _message: None)
        return store, ident.load_or_create(store, name=name)

    return make


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "home", notice=lambda _message: None)
