"""The plugin's modules live in src/<group>/, with no package named after the plugin."""

import importlib
import importlib.util
import tomllib
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
SRC = PLUGIN / "src"
GROUPS = ("clients", "commands", "files", "text", "work")


class LayoutTest(unittest.TestCase):
    def test_each_group_resolves_under_src(self):
        for group in GROUPS:
            spec = importlib.util.find_spec(group)
            assert spec is not None and spec.origin is not None, group
            self.assertTrue(Path(spec.origin).resolve().is_relative_to(SRC / group), (group, spec.origin))

    def test_no_package_named_after_the_plugin(self):
        with self.assertRaises(ModuleNotFoundError):
            importlib.import_module("transcribecore")

    def test_manifest_declares_the_host_server_on_its_port_and_the_container_default_url_matches(self):
        m = tomllib.loads((PLUGIN / "plugin.toml").read_text())
        self.assertEqual((m["server"]["port"], m["server"]["cmd"]), (7862, "uv"))
        for path in (PLUGIN / "server" / "pyproject.toml", PLUGIN / "server" / "src" / "serve.py"):
            self.assertTrue(path.is_file(), path)  # the [server] args resolve from the plugin folder
        self.assertIn("http://host.docker.internal:7862", (PLUGIN / "src" / "commands" / "run.py").read_text())
