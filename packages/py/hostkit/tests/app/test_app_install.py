"""Installing a plugin with an [app] section, into a temp dock home. No runtime needed."""

from pathlib import Path

import pytest

from hostkit.manifest import Manifest, ManifestError
from hostkit.store import Store

PLUGINS = Path(__file__).resolve().parents[5] / "plugins"

MANIFEST = """\
id = "dev.dock.sample"
version = "{version}"
api_version = "2"
description = "x"

[run]
container = {{ cmd = "python3", args = ["/plugin/main.py"] }}

[[commands]]
name = "go"
inputs = [{{ name = "action", type = "string" }}]

[app]
title = "Sample"
screen = "{screen}"
command = "{command}"
colour = "blue"

[app.tables]
t = ["a"]

[[app.tabs]]
title = "All"
table = "t"
line = "{{a}}"
"""


def make_plugin(root, version="1.0.0", screen="list", command="go"):
    root.mkdir()
    (root / "plugin.toml").write_text(MANIFEST.format(version=version, screen=screen, command=command))
    (root / "Dockerfile").write_text("FROM scratch\n")
    return root


# AC1, AC3. Bug caught: the manifest does not carry the section, or carries an unknown key or screen on.
def test_a_manifest_carries_the_checked_section(tmp_path):
    assert Manifest.load(make_plugin(tmp_path / "p")).app == {
        "title": "Sample",
        "screen": "list",
        "command": "go",
        "tables": {"t": ["a"]},
        "tabs": [{"title": "All", "table": "t", "line": "{a}", "buttons": [], "actions": []}],
    }
    assert Manifest.load(make_plugin(tmp_path / "grid", screen="grid")).app is None


# AC2. Bug caught: a broken section is found only after the installed version was replaced, or ends in a traceback.
def test_a_broken_section_fails_the_install_and_the_earlier_version_stays(tmp_path):
    store = Store(tmp_path / "home")
    store.install(make_plugin(tmp_path / "good"))
    bad = make_plugin(tmp_path / "bad", "1.0.1", command="gone")
    with pytest.raises(ManifestError, match=r"plugin\.toml: app: 'command': .*'gone'"):
        store.install(bad)
    assert store.index()["dev.dock.sample"]["version"] == "1.0.0"


# R28, R30, R31. Bug caught: the section of a real plugin is refused, so it can not be installed, or a part is dropped.
@pytest.mark.parametrize(("name", "tabs", "tables"), [
    ("radio", ["Stations", "Favorites"], {"stations", "favorites", "now", "countries", "genres"}),
    ("find", ["Passages"], {"passages"}),
    ("record", ["Microphones", "Interrupted"], {"mics", "kept"}),
])
def test_the_real_manifests_load_with_their_screens(name, tabs, tables):
    app = Manifest.load(PLUGINS / name).app
    assert app is not None
    assert ([tab["title"] for tab in app["tabs"]], set(app["tables"])) == (tabs, tables)
