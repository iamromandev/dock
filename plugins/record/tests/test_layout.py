"""The plugin's modules live in src/<group>/, and its manifest keeps the helper on this Mac."""

import importlib
import importlib.util
import tomllib
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent
SRC = PLUGIN / "src"


@pytest.fixture
def manifest():
    return tomllib.loads((PLUGIN / "plugin.toml").read_text())


def test_each_group_resolves_under_src():
    for group in ("commands", "clients", "files", "text"):
        spec = importlib.util.find_spec(group)
        assert spec is not None and spec.origin is not None, group
        assert Path(spec.origin).resolve().is_relative_to(SRC / group), (group, spec.origin)


def test_no_package_is_named_after_the_plugin():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("record")


def test_the_helper_works_only_for_this_mac_and_on_the_port_the_client_asks(manifest):
    from clients import client
    assert manifest["server"]["local_only"] is True
    assert client.DEFAULT_URL.endswith(f":{manifest['server']['port']}")


def test_the_plugin_may_write_in_the_out_folder_and_reach_the_helper_and_no_more(manifest):
    # without fs:write:cwd dock does not mount the out folder, and no recording could be saved
    assert sorted(manifest["capabilities"]["permissions"]) == ["fs:write:cwd", "network"]


def test_no_input_skips_a_question(manifest):
    (command,) = manifest["commands"]
    assert [i["name"] for i in command["inputs"]] == ["action", "minutes", "mic", "output", "device"]
