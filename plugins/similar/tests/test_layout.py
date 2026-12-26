"""The plugin's modules live in src/<group>/, its manifest asks for no more than it needs, and the two lists of pinned
packages agree."""

import importlib.util
import re
import tomllib
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
SRC = PLUGIN / "src"
GROUPS = ("commands", "files", "image", "text", "work")


def test_each_group_resolves_under_src_and_none_is_named_after_the_plugin():
    for group in GROUPS:
        spec = importlib.util.find_spec(group)
        assert spec is not None and spec.origin is not None, group
        assert Path(spec.origin).resolve().is_relative_to(SRC / group), (group, spec.origin)
    assert importlib.util.find_spec("similar") is None


def test_the_manifest_has_two_permissions_and_its_inputs():  # AC21
    manifest = tomllib.loads((PLUGIN / "plugin.toml").read_text())
    assert (manifest["id"], manifest["version"], manifest["kit"]) == ("dev.dock.similar", "0.1.0", "plugkit")
    assert manifest["capabilities"] == {"permissions": ["fs:read:in", "fs:write:cwd"], "env": ["DOCK_SIMILAR_MAX_FILES"]}
    assert "server" not in manifest
    [command] = manifest["commands"]
    assert command["name"] == "similar"
    assert {item["name"]: (item["type"], item.get("flag"), item.get("short")) for item in command["inputs"]} == {
        "files": ("list", None, None), "subfolders": ("bool", "--subfolders", None),
        "match": ("string", "--match", None), "output": ("string", "--output", "-o")}


def test_both_lock_files_pin_the_same_versions():
    locked = {p["name"]: p["version"] for p in tomllib.loads((PLUGIN / "uv.lock").read_text())["package"]}
    pinned = dict(re.findall(r"^([\w-]+)==(\S+)", (PLUGIN / "requirements.txt").read_text(), re.M))
    assert sorted(pinned) == ["pillow", "pillow-heif"]
    assert pinned == {name: locked[name] for name in pinned}
