"""The host modules import as top-level modules, on their own, and carry the version."""

import importlib
import sys

import pytest


def test_host_imports_without_src():
    # bug: a host module still needs `src`, so importing the host alone fails
    assert "src" not in sys.modules
    for name in ("lifecycle", "flow", "ui"):
        importlib.import_module(name)
    assert "src" not in sys.modules


def test_old_package_name_is_gone():
    # bug: a leftover dock_host package keeps old imports working and hides a missed rewrite
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("dock_host")


def test_version_module_holds_the_versions():
    # bug: the versions are lost in the move, so the server hello reports the wrong ones
    import version

    assert (version.__version__, version.API_VERSION) == ("0.2.0", "2")
