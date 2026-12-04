"""The plugin's modules live in src/<group>/, and its manifest and Dockerfile say what the spec says."""

import importlib
import importlib.util
import sys
import tomllib
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent
SRC = PLUGIN / "src"
GROUPS = ("commands", "files", "media", "subs")
HOSTKIT = PLUGIN.parent.parent / "packages" / "py" / "hostkit" / "src"


def manifest():
    sys.path.insert(0, str(HOSTKIT))  # hostkit is stdlib only; it is the code that loads the manifest in production
    try:
        return importlib.import_module("hostkit.manifest").Manifest.load(PLUGIN)
    finally:
        sys.path.remove(str(HOSTKIT))


@pytest.mark.parametrize("group", GROUPS)
def test_each_group_resolves_under_src(group):
    spec = importlib.util.find_spec(group)
    assert spec is not None and spec.origin is not None, group
    assert Path(spec.origin).resolve().is_relative_to(SRC / group), (group, spec.origin)


def test_manifest_loads_with_hostkit_and_declares_the_spec():
    m = manifest()
    assert (m.id, m.version) == ("dev.dock.subtitle", "0.1.0")
    raw = tomllib.loads((PLUGIN / "plugin.toml").read_text())
    assert raw["capabilities"]["permissions"] == ["fs:read:in", "fs:write:cwd"]
    [command] = raw["commands"]
    assert command["name"] == "subtitle"
    assert set(command["keywords"]) >= {"subtitle", "srt", "vtt", "burn"}
    assert "subtitle <video> <subs>" in command["summary"] and "--burn" in command["summary"]
    inputs = {i["name"]: i for i in command["inputs"]}
    assert [n for n, i in inputs.items() if i.get("required")] == ["video", "subs"]
    assert inputs["burn"]["type"] == "bool"
    assert {n: i.get("flag") for n, i in inputs.items() if "flag" in i} == {"burn": "--burn", "lang": "--lang", "output": "--output"}
    assert inputs["output"]["short"] == "-o"


def test_dockerfile_installs_ffmpeg_and_the_font_on_the_pinned_python():
    text = (PLUGIN / "Dockerfile").read_text()
    assert text.startswith("FROM python:3.15.2-slim")
    assert "apt-get install -y --no-install-recommends ffmpeg fonts-dejavu-core" in text
