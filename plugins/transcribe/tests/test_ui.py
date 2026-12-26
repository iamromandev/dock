"""The form of the cross app is drawn from plugin.toml; what it declares is what the plugin's check takes."""

import tempfile
import tomllib
import unittest
from pathlib import Path

from commands.run import check

COMMAND = tomllib.loads((Path(__file__).resolve().parent.parent / "plugin.toml").read_text())["commands"][0]


class UiSectionTest(unittest.TestCase):
    def test_the_declared_defaults_ask_for_what_a_file_alone_asks_for(self):
        defaults = {i["name"]: i["default"] for i in COMMAND["inputs"] if "default" in i}
        self.assertEqual(defaults, {"format": "txt"})
        with tempfile.TemporaryDirectory() as cwd:
            self.assertEqual(check(defaults, "talk.mp4", cwd), check({}, "talk.mp4", cwd))
