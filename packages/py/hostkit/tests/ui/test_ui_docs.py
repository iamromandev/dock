"""The `ui` example of docs/PLUGINS.md is a manifest an author can copy."""

import re
from pathlib import Path

from hostkit.manifest import Manifest

DOC = Path(__file__).resolve().parents[5] / "docs" / "PLUGINS.md"


# AC22, R25. Bug caught: the documented example does not load, or uses keys that dock drops without a word.
def test_the_ui_example_in_the_plugin_guide_loads_as_a_manifest(tmp_path):
    examples = [b for b in re.findall(r"```toml\n(.*?)```", DOC.read_text(encoding="utf-8"), re.S) if "[commands.ui" in b]
    assert len(examples) == 1
    (tmp_path / "plugin.toml").write_text(examples[0])
    (tmp_path / "Dockerfile").write_text("FROM scratch\n")
    ui = Manifest.load(tmp_path).commands[0].ui
    assert ui is not None and ui["title"] and ui["submit"]
    assert {k for f in ui["fields"].values() for k in f} == {
        "label", "help", "group", "widget", "min", "max", "step", "choices"
    }
