import pytest

from rig import Tools


@pytest.fixture
def home(tmp_path):
    folder = tmp_path / "home"
    folder.mkdir()
    return folder


@pytest.fixture
def tools(tmp_path):
    return Tools(tmp_path / "tools")
