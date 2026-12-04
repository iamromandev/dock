"""The manifest says what the plugin may do and which server it runs; the makefile has its targets."""

import tomllib
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent


def test_manifest_inputs_permissions_env_and_server():
    # catches: a missing permission or env var, a wrong server port, or a changed input flag or default
    m = tomllib.loads((PLUGIN / "plugin.toml").read_text())
    assert (m["id"], m["version"], m["api_version"], m["kit"]) == ("dev.dock.news", "0.1.0", "2", "plugkit")
    assert m["run"]["container"] == {"cmd": "python3", "args": ["/plugin/main.py"]}
    assert m["capabilities"]["permissions"] == ["llm", "network", "fs:write:cwd"]
    assert m["capabilities"]["env"] == ["DOCK_NEWS_SEARX_URL"]
    assert m["server"] == {
        "cmd": "uv",
        "args": ["run", "--project", "server", "python", "server/src/serve.py"],
        "port": 7866,
        "start_timeout": 120,
    }
    (cmd,) = m["commands"]
    assert cmd["name"] == "news"
    assert cmd["inputs"] == [
        {"name": "topic", "type": "string", "required": True},
        {"name": "since", "type": "string", "flag": "--since", "default": "24h"},
        {"name": "max", "type": "int", "flag": "--max", "default": 20},
        {"name": "output", "type": "string", "flag": "--output", "short": "-o"},
    ]


def test_makefile_has_the_news_targets():
    # catches: a target missing from the makefile or the install line
    make = (PLUGIN.parent.parent / "makefile").read_text()
    for target in ("install", "check", "check-ci", "test", "clean"):
        assert f"\nnews-{target}:" in make
        assert f"news-{target}" in make.split(".PHONY")[1].split("\n\n")[0]
    assert "news:install" in make
