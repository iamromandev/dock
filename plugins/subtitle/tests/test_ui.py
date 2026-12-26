"""The form of the cross app is drawn from plugin.toml; what it declares is what the plugin's check takes."""

import tomllib
import unittest
from pathlib import Path

from media import plan

COMMAND = tomllib.loads((Path(__file__).resolve().parent.parent / "plugin.toml").read_text())["commands"][0]
FIELDS = COMMAND.get("ui", {}).get("fields", {})


class UiSectionTest(unittest.TestCase):
    def test_the_accepted_extensions_are_those_of_the_code(self):
        self.assertEqual(FIELDS.get("video", {}).get("accept"), list(plan.VIDEO_EXT))
        self.assertEqual(FIELDS.get("subs", {}).get("accept"), list(plan.SUBS_EXT))
        self.assertEqual([i["name"] for i in COMMAND["inputs"] if "default" in i], [])
