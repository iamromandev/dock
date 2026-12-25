"""The limits and defaults that the form is drawn from are the ones the plugin's input check enforces."""

import tomllib
import unittest
from pathlib import Path

from commands.check import check
from plugkit.cancel import Failure

COMMAND = tomllib.loads((Path(__file__).resolve().parent.parent / "plugin.toml").read_text())["commands"][0]
RESULT = {"seconds": 1, "seed": 2}  # where check() returns each value


class UiSectionTest(unittest.TestCase):
    def setUp(self):
        self.inputs = {i["name"]: i for i in COMMAND["inputs"]}
        self.fields = COMMAND["ui"]["fields"]

    def test_the_seconds_and_the_seed_have_the_limits_of_the_check(self):
        for name, at in RESULT.items():
            field = self.fields[name]
            with self.subTest(name):
                self.assertLessEqual({"min", "max"}, field.keys())
                for value in (field["min"], field["max"]):
                    self.assertEqual(check({"prompt": "p", name: value})[at], value)
                for value in (field["min"] - 1, field["max"] + 1):
                    with self.assertRaises(Failure):
                        check({"prompt": "p", name: value})

    def test_the_declared_defaults_ask_for_what_a_prompt_alone_asks_for(self):
        defaults = {name: i["default"] for name, i in self.inputs.items() if "default" in i}
        self.assertEqual(sorted(defaults), ["seconds"])
        alone = check({"prompt": "p"})
        self.assertEqual(check({"prompt": "p", **defaults}), alone)
        self.assertEqual(alone[RESULT["seconds"]], 30)
