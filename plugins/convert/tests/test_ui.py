"""The form of the cross app is drawn from plugin.toml; what it declares is what the plugin's check takes."""

import tomllib
import unittest
from pathlib import Path

from media import plan

COMMAND = tomllib.loads((Path(__file__).resolve().parent.parent / "plugin.toml").read_text())["commands"][0]
FIELDS = COMMAND.get("ui", {}).get("fields", {})


class UiSectionTest(unittest.TestCase):
    def test_the_choices_are_the_targets_and_levels_of_the_code(self):
        self.assertEqual(FIELDS.get("to", {}).get("choices"), list(plan.TARGETS))
        self.assertEqual(FIELDS.get("quality", {}).get("choices"), list(plan.LEVELS))
        # a default is sent as an input, and a sent quality makes wav, flac and gif warn that it is ignored
        self.assertEqual([i["name"] for i in COMMAND["inputs"] if "default" in i], [])
