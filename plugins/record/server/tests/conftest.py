import tempfile

import pytest

import rig
from audio import Store
from recorder import Recorder


@pytest.fixture(autouse=True)
def temp(tmp_path, monkeypatch):
    """The folder for temporary files: a test can see what is left in it."""
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


@pytest.fixture
def fakes(tmp_path):
    return rig.Fakes(tmp_path / "bin")


@pytest.fixture
def data(tmp_path):
    folder = tmp_path / "data"
    folder.mkdir()
    return folder


@pytest.fixture
def store(data, fakes):
    return Store(data, fakes.programs, now=lambda: rig.NOW)


@pytest.fixture
def clock():
    return rig.Clock()


@pytest.fixture
def recorder(store, fakes, clock):
    r = Recorder(store, fakes.programs, clock)
    yield r
    r.close()
    assert fakes.alive() == []  # whatever the test did, no recorder outlives it
