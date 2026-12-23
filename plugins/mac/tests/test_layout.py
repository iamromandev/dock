"""The plugin's modules live in src/<group>/, and its manifest declares the helper and no way around a confirmation."""

import importlib
import importlib.util
import os
import tomllib
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent
SRC = PLUGIN / "src"
GROUPS = ("commands", "clients", "text")


@pytest.fixture
def manifest():
    return tomllib.loads((PLUGIN / "plugin.toml").read_text())


@pytest.mark.parametrize("group", GROUPS)
def test_each_group_resolves_under_src(group):
    spec = importlib.util.find_spec(group)
    assert spec is not None and spec.origin is not None, group
    assert Path(spec.origin).resolve().is_relative_to(SRC / group), (group, spec.origin)


def test_no_package_is_named_after_the_plugin():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("mac")


def test_the_manifest_starts_the_helper_on_its_port_with_a_script_that_can_run(manifest):
    assert (manifest["server"]["cmd"], manifest["server"]["port"]) == ("server/start.sh", 7870)
    assert os.access(PLUGIN / "server" / "start.sh", os.X_OK)


def test_no_input_skips_a_confirmation(manifest):
    (command,) = manifest["commands"]
    assert {i["name"] for i in command["inputs"]} == {"action", "permanent", "min_mb", "days", "list", "targets"}
