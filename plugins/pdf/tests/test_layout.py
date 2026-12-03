"""The plugin's modules live in src/<group>/, and its manifest and Dockerfile say what the spec says."""

import importlib
import importlib.util
import sys
import tomllib
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent
SRC = PLUGIN / "src"
GROUPS = ("commands", "files", "pdf")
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


def test_manifest_loads_through_hostkit_with_the_list_input():
    m = manifest()
    assert (m.id, m.version) == ("dev.dock.pdf", "0.1.0")
    [command] = m.commands
    specs = {s.name: s for s in command.inputs}
    assert specs["files"].type == "list" and specs["files"].required and specs["files"].flag is None
    assert specs["action"].required and specs["action"].type == "string"
    assert (specs["every"].type, specs["every"].flag) == ("int", "--every")
    assert (specs["pages"].flag, specs["quality"].flag) == ("--pages", "--quality")
    assert (specs["out"].flag, specs["out"].short) == ("--out", "-o")
    parse_args = importlib.import_module("hostkit.inputs").parse_args  # already imported by manifest()
    assert parse_args(command.inputs, ["rotate", "a.pdf", "90", "--pages", "1-2"]) == {
        "action": "rotate", "files": ["a.pdf", "90"], "pages": "1-2"}


def test_manifest_declares_permissions_env_and_keywords():
    raw = tomllib.loads((PLUGIN / "plugin.toml").read_text())
    assert raw["capabilities"]["permissions"] == ["fs:read:in", "fs:write:cwd"]
    assert raw["capabilities"]["env"] == ["DOCK_PDF_MAX_BYTES", "DOCK_PDF_MAX_PAGES"]
    [command] = raw["commands"]
    assert command["name"] == "pdf"
    assert set(command["keywords"]) == {"pdf", "merge", "split", "pages", "rotate", "compress", "combine", "decrypt", "encrypt", "password"}
    for word in ("info", "merge", "split", "pages", "rotate", "compress", "decrypt", "encrypt", "images"):
        assert word in command["summary"]


def test_dockerfile_installs_hashed_requirements_with_pikepdf():
    text = (PLUGIN / "Dockerfile").read_text()
    assert text.startswith("FROM python:3.15.2-slim")
    assert "pip install --no-cache-dir --require-hashes -r requirements.txt" in text
    reqs = (PLUGIN / "requirements.txt").read_text().replace("\\\n", " ")
    pins = {}
    for line in reqs.splitlines():
        if line.strip() and not line.strip().startswith("#"):
            name, _, rest = line.partition("==")
            pins[name.strip().lower()] = rest
    assert all("--hash=sha256:" in rest for rest in pins.values())
    assert "pikepdf" in pins
    assert "pillow" in pins  # the images and compress actions use Pillow directly
    assert tomllib.loads((PLUGIN / "pyproject.toml").read_text())["project"]["dependencies"] == [
        "pikepdf==10.18.3", "pillow==13.0.0"]
    assert "plugkit" not in pins
