"""brain has no groups: its one module is src/main.py, with no package named after the plugin."""

import importlib
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"


class LayoutTest(unittest.TestCase):
    def test_no_package_named_after_the_plugin(self):
        with self.assertRaises(ModuleNotFoundError):
            importlib.import_module("braincore")

    def test_main_lives_in_src(self):
        self.assertTrue((SRC / "main.py").is_file())
