"""The form of the cross app is drawn from plugin.toml; what it declares is what the plugin's check takes."""

import tomllib
import unittest
from pathlib import Path

from files import sources
from text import prompt

COMMAND = tomllib.loads((Path(__file__).resolve().parent.parent / "plugin.toml").read_text())["commands"][0]
FIELDS = COMMAND.get("ui", {}).get("fields", {})


class UiSectionTest(unittest.TestCase):
    def test_the_accepted_extensions_and_the_named_model_are_those_of_the_code(self):
        self.assertEqual(FIELDS.get("files", {}).get("accept"), [suffix[1:] for suffix in sources.SUFFIXES])
        self.assertIn(prompt.MODEL, FIELDS.get("model", {}).get("help", ""))
        # a default is sent as an input, and --forget refuses a sent model
        self.assertEqual([i["name"] for i in COMMAND["inputs"] if "default" in i], [])
