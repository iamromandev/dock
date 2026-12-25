"""The choices and defaults that the form is drawn from are the ones the plugin's input check enforces."""

import tempfile
import tomllib
import unittest
from pathlib import Path

from commands.check import AUDIENCES, LENGTHS, check
from plugkit.cancel import Failure

COMMAND = tomllib.loads((Path(__file__).resolve().parent.parent / "plugin.toml").read_text())["commands"][0]
RESULT = {"audience": 0, "length": 1}  # where check() returns each value


class UiSectionTest(unittest.TestCase):
    def setUp(self):
        self.inputs = {i["name"]: i for i in COMMAND["inputs"]}
        self.fields = COMMAND["ui"]["fields"]

    def test_the_choices_are_the_ones_the_check_accepts(self):
        for name, known in (("audience", AUDIENCES), ("length", LENGTHS)):
            with self.subTest(name), tempfile.TemporaryDirectory() as cwd:
                choices = self.fields[name]["choices"]
                self.assertEqual(choices, list(known))
                for value in choices:
                    self.assertEqual(check({name: value}, cwd)[RESULT[name]], value)
                with self.assertRaises(Failure):
                    check({name: "unknown"}, cwd)

    def test_the_declared_defaults_ask_for_what_a_prompt_alone_asks_for(self):
        defaults = {name: i["default"] for name, i in self.inputs.items() if "default" in i}
        self.assertEqual(sorted(defaults), ["audience", "length"])
        with tempfile.TemporaryDirectory() as cwd:
            # The default name holds the time, so both runs are given one.
            given = {"prompt": "p", "output": "s.md"}
            alone = check(given, cwd)
            self.assertEqual(check({**given, **defaults}, cwd), alone)
        self.assertEqual(alone[:2], ("kids", "short"))
