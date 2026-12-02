"""The plugin's modules live in src/<group>/, and its manifest and Dockerfile say what the spec says."""

import importlib
import importlib.util
import sys
import tomllib
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent
SRC = PLUGIN / "src"
GROUPS = ("commands", "files", "net", "text")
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
    assert (m.id, m.version) == ("dev.dock.web", "0.1.0")
    raw = tomllib.loads((PLUGIN / "plugin.toml").read_text())
    assert raw["capabilities"]["permissions"] == ["network", "fs:write:cwd"]
    assert raw["capabilities"]["env"] == ["DOCK_WEB_ALLOW_PRIVATE", "DOCK_WEB_MAX_BYTES", "DOCK_WEB_TIMEOUT"]
    [command] = raw["commands"]
    assert command["name"] == "web"
    assert set(command["keywords"]) == {"web", "webpage", "page", "article", "website", "url", "read", "scrape", "clip"}
    assert "web <url> [-o name] [--no-links] [--no-images]" in command["summary"]
    inputs = {i["name"]: i for i in command["inputs"]}
    assert [n for n, i in inputs.items() if i.get("required")] == ["url"]
    assert inputs["out"]["short"] == "-o"


def test_dockerfile_installs_hashed_requirements_pinning_trafilatura_and_lxml():
    text = (PLUGIN / "Dockerfile").read_text()
    assert text.startswith("FROM python:3.15.2-slim")
    assert "COPY requirements.txt" in text
    assert "pip install --no-cache-dir --require-hashes -r requirements.txt" in text
    # each requirement is name==version with at least one hash; the continuation lines hold the hashes
    reqs = (PLUGIN / "requirements.txt").read_text().replace("\\\n", " ")
    pins = {}
    for line in reqs.splitlines():
        if line.strip() and not line.strip().startswith("#"):
            name, _, rest = line.partition("==")
            pins[name.strip()] = rest
    for name in ("trafilatura", "lxml"):
        assert "--hash=sha256:" in pins[name], name
    assert all("--hash=sha256:" in rest for rest in pins.values())
    assert "plugkit" not in pins
