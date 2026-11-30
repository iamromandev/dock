"""The kit is the `plugkit` package under src/plugkit; the old name is gone."""

import importlib
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"


class Package(unittest.TestCase):
    def test_plugkit_rpc_resolves_under_src_plugkit(self):
        rpc = importlib.import_module("plugkit.rpc")
        self.assertEqual(Path(rpc.__file__).resolve(), SRC / "plugkit" / "rpc.py")

    def test_old_name_is_not_importable(self):
        with self.assertRaises(ModuleNotFoundError):
            importlib.import_module("dock" + "_plugin")
