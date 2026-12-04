"""The manifest says what the plugin may do and which server it uses; the font ships."""

import tomllib
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent


def test_manifest_permissions_server_and_env():
    # catches: a missing permission or env var, or a missing image server
    m = tomllib.loads((PLUGIN / "plugin.toml").read_text())
    assert m["uses_servers"] == ["dev.dock.image"]
    assert m["capabilities"]["permissions"] == ["llm", "network", "fs:read:in", "fs:write:cwd"]
    assert m["capabilities"]["env"] == ["DOCK_IMAGE_URL"]


def test_the_font_and_its_licence_ship_and_the_dockerfile_copies_them():
    # catches: a plugin image without the font or the licence
    fonts = PLUGIN / "src" / "fonts"
    assert (fonts / "DejaVuSans-Bold.ttf").stat().st_size > 100_000
    assert "Permission is hereby granted" in (fonts / "LICENSE").read_text()
    docker = (PLUGIN / "Dockerfile").read_text()
    assert "COPY src/ /plugin/" in docker and "pillow==13.0.0" in docker and "fonttools" in docker
