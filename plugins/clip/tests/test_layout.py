"""The plugin's modules live in src/<group>/, and its manifest and Dockerfile declare what the plugin needs."""

import importlib
import importlib.util
import sys
import tomllib
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent
SRC = PLUGIN / "src"
GROUPS = ("commands", "clients", "text", "media", "pick", "files")
HOSTKIT = PLUGIN.parent.parent / "packages" / "py" / "hostkit" / "src"


@pytest.mark.parametrize("group", GROUPS)
def test_each_group_resolves_under_src(group):
    spec = importlib.util.find_spec(group)
    assert spec is not None and spec.origin is not None, group
    assert Path(spec.origin).resolve().is_relative_to(SRC / group), (group, spec.origin)


def test_manifest_loads_with_hostkit_and_declares_permissions_server_and_env():
    sys.path.insert(0, str(HOSTKIT))  # hostkit is stdlib only; it is the code that loads the manifest in production
    try:
        m = importlib.import_module("hostkit.manifest").Manifest.load(PLUGIN)
    finally:
        sys.path.remove(str(HOSTKIT))
    assert (m.id, m.version) == ("dev.dock.clip", "0.1.0")
    raw = tomllib.loads((PLUGIN / "plugin.toml").read_text())
    assert raw["capabilities"]["permissions"] == ["llm", "network", "fs:read:in", "fs:write:cwd"]
    assert raw["capabilities"]["env"] == ["DOCK_TRANSCRIBE_URL"]
    assert raw["uses_servers"] == ["dev.dock.transcribe"]
