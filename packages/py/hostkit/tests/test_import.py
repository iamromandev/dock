"""The host modules import as the hostkit package, which carries the version."""

import importlib
from pathlib import Path

import pytest

import hostkit


def test_modules_resolve_under_the_package_source():
    # bug: hostkit resolves to a stale install or the wrong folder, so the tests check other code
    store = importlib.import_module("hostkit.store")
    assert Path(store.__file__).resolve().parent == Path(__file__).resolve().parents[1] / "src" / "hostkit"


def test_bare_module_names_are_gone():
    # bug: a leftover top-level module (or a path entry for src/hostkit) keeps old imports working
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("store")


def test_package_holds_the_versions():
    # bug: the versions are lost in the move, so the server hello reports the wrong ones
    assert (hostkit.__version__, hostkit.API_VERSION) == ("0.2.0", "2")
