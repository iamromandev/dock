"""The `ui` examples of docs/PLUGINS.md are manifests an author can copy."""

import re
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
