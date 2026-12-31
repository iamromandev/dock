"""The plugin's modules live in src/<group>/, with no package named after the plugin; the manifest matches the spec."""

import importlib
import importlib.util
import tomllib
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
SRC = PLUGIN / "src"
GROUPS = ("clients", "commands", "text")


class LayoutTest(unittest.TestCase):
    def test_each_group_resolves_under_src(self):
        for group in GROUPS:
            spec = importlib.util.find_spec(group)
            assert spec is not None and spec.origin is not None, group
            self.assertTrue(Path(spec.origin).resolve().is_relative_to(SRC / group), (group, spec.origin))

    def test_no_package_named_after_the_plugin(self):
        with self.assertRaises(ModuleNotFoundError):
            importlib.import_module("radiocore")

    def test_the_manifest_matches_the_spec(self):
        m = tomllib.loads((PLUGIN / "plugin.toml").read_text(encoding="utf-8"))
        self.assertEqual((m["id"], m["version"], m["api_version"]), ("dev.dock.radio", "0.2.0", "2"))
        self.assertEqual(m["capabilities"]["permissions"], ["network"])
        self.assertEqual(m["capabilities"]["env"], ["DOCK_RADIO_URL", "DOCK_RADIO_DIRECTORY"])
        self.assertEqual(m["server"]["port"], 7864)  # dock starts the host server (once approved) before a command
        self.assertEqual(m["server"]["cmd"], "uv")
        self.assertIn("http://host.docker.internal:7864", (PLUGIN / "src" / "clients" / "player.py").read_text())
        for path in (PLUGIN / "server" / "pyproject.toml", PLUGIN / "server" / "src" / "serve.py"):
            self.assertTrue(path.is_file(), path)  # the [server] args resolve from the plugin folder
        (cmd,) = m["commands"]
        self.assertEqual(cmd["name"], "radio")
        self.assertIn("channels country <name|code>", cmd["summary"])
        self.assertEqual([i["name"] for i in cmd["inputs"]], ["action", "target", "name", "extra", "country", "tag", "station",
                                                       "favorite"])
        self.assertEqual(cmd["inputs"][0], {"name": "action", "type": "string", "required": True})
