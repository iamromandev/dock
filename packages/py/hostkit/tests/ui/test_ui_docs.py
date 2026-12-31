"""The `ui` and `[app]` examples of docs/PLUGINS.md are manifests an author can copy."""

import re
import tomllib
from pathlib import Path

from hostkit.manifest import Manifest

DOC = Path(__file__).resolve().parents[5] / "docs" / "PLUGINS.md"


# AC22, R25, file-picker AC24. Bug caught: a documented example does not load, uses keys that dock drops without a word,
# or the file widget is shown without what it needs.
def test_the_ui_examples_in_the_plugin_guide_load_as_manifests(tmp_path):
    examples = [b for b in re.findall(r"```toml\n(.*?)```", DOC.read_text(encoding="utf-8"), re.S) if "[commands.ui" in b]
    assert len(examples) == 2
    fields = []
    for i, example in enumerate(examples):
        folder = tmp_path / str(i)
        folder.mkdir()
        (folder / "plugin.toml").write_text(example)
        (folder / "Dockerfile").write_text("FROM scratch\n")
        ui = Manifest.load(folder).commands[0].ui
        assert ui is not None and ui["title"] and ui["submit"]
        fields += ui["fields"].values()
    assert {k for f in fields for k in f} == {
        "label", "help", "group", "widget", "min", "max", "step", "choices", "accept"
    }
    assert "file" in {f.get("widget") for f in fields}


# Bug caught: the documented list screen does not load, or holds a key that dock drops without a word.
def test_the_list_screen_example_in_the_plugin_guide_loads_as_a_manifest(tmp_path):
    examples = [b for b in re.findall(r"```toml\n(.*?)```", DOC.read_text(encoding="utf-8"), re.S) if "[app]" in b]
    assert len(examples) == 1
    (tmp_path / "plugin.toml").write_text(examples[0])
    (tmp_path / "Dockerfile").write_text("FROM scratch\n")
    app = Manifest.load(tmp_path).app
    written = tomllib.loads(examples[0])["app"]
    for tab in written["tabs"]:
        tab.setdefault("buttons", [])
        tab.setdefault("actions", [])
    assert app == written
    assert {"start", "search", "filters", "status"} <= set(app)
