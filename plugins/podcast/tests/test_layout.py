"""The plugin's modules live in src/<group>/, the manifest says what the plugin may do, the makefile has its targets."""

import tomllib
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent


def test_manifest_inputs_permissions_env_and_servers():
    # catches: a missing permission (llm, network), env var, used server or input flag
    m = tomllib.loads((PLUGIN / "plugin.toml").read_text())
    assert (m["id"], m["version"], m["api_version"], m["kit"]) == ("dev.dock.podcast", "0.1.0", "2", "plugkit")
    assert m["uses_servers"] == ["dev.dock.narrate"]
    assert m["run"]["container"] == {"cmd": "python3", "args": ["/plugin/main.py"]}
    assert m["capabilities"]["permissions"] == ["llm", "network", "fs:read:in", "fs:write:cwd"]
    assert m["capabilities"]["env"] == ["DOCK_NARRATE_URL", "DOCK_NARRATE_MODEL", "DOCK_PODCAST_MAX_BYTES"]
    (cmd,) = m["commands"]
    assert cmd["name"] == "podcast"
    assert cmd["keywords"] == ["podcast", "conversation", "dialogue", "audio", "listen", "discussion"]
    assert cmd["inputs"] == [
        {"name": "file", "type": "string"},
        {"name": "from_script", "type": "string", "flag": "--from-script"},
        {"name": "length", "type": "string", "flag": "--length"},
        {"name": "voices", "type": "string", "flag": "--voices"},
        {"name": "music", "type": "string", "flag": "--music"},
        {"name": "output", "type": "string", "flag": "--output", "short": "-o"},
    ]


def test_makefile_has_the_podcast_targets():
    # catches: a target missing from the makefile or the install line
    make = (PLUGIN.parent.parent / "makefile").read_text()
    for target in ("install", "check", "check-ci", "test", "clean"):
        assert f"\npodcast-{target}:" in make
        assert f"podcast-{target}" in make.split(".PHONY")[1].split("\n\n")[0]
    assert "podcast:install" in make
