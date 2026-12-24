"""The plugin's modules live in src/<group>/, with no package named after the plugin, and its manifest asks for
no more than it needs."""

import importlib
import importlib.util
import tomllib
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
SRC = PLUGIN / "src"
GROUPS = ("commands", "files", "text", "work")


class LayoutTest(unittest.TestCase):
    def test_each_group_resolves_under_src(self):
        for group in GROUPS:
            spec = importlib.util.find_spec(group)
            assert spec is not None and spec.origin is not None, group
            self.assertTrue(Path(spec.origin).resolve().is_relative_to(SRC / group), (group, spec.origin))

    def test_no_package_named_after_the_plugin(self):
        with self.assertRaises(ModuleNotFoundError):
            importlib.import_module("findcore")

    def test_the_permissions_are_exactly_the_two(self):  # NFR1
        manifest = tomllib.loads((PLUGIN / "plugin.toml").read_text())
        self.assertEqual(sorted(manifest["capabilities"]["permissions"]), ["fs:read:in", "fs:write:cwd"])
        self.assertNotIn("server", manifest)


if __name__ == "__main__":
    unittest.main()
