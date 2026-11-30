"""The plugin's modules live in src/<group>/, with no package named after the plugin."""

import importlib
import importlib.util
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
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
