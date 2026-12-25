"""The limits and defaults that the form is drawn from are the ones the plugin's input check enforces."""

import os
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

from commands.check import check, size_in
from plugkit.cancel import Failure

COMMAND = tomllib.loads((Path(__file__).resolve().parent.parent / "plugin.toml").read_text())["commands"][0]


class UiSectionTest(unittest.TestCase):
    def setUp(self):
        self.inputs = {i["name"]: i for i in COMMAND["inputs"]}
        self.fields = COMMAND["ui"]["fields"]

    def test_the_sides_have_the_default_and_the_limits_of_the_check(self):
        for side in ("width", "height"):
            field, default = self.fields[side], self.inputs[side]["default"]
            low, high, step = field["min"], field["max"], field["step"]
            self.assertEqual(size_in({}, side), default, side)
            self.assertEqual(size_in({side: low - step}, side), low, side)
            self.assertEqual(size_in({side: high + step}, side), high, side)
            self.assertEqual(size_in({side: low + step}, side), low + step, side)

    def test_the_steps_and_the_seed_have_the_limits_of_the_check(self):
        for name in ("steps", "seed"):
            field = self.fields[name]
            with self.subTest(name), tempfile.TemporaryDirectory() as cwd:
                self.assertLessEqual({"min", "max"}, field.keys())
                for value in (field["min"], field["max"]):
                    self.assertEqual(check({"prompt": "p", name: value}, cwd)[0][name], value)
                for value in (field["min"] - 1, field["max"] + 1):
                    with self.assertRaises(Failure):
                        check({"prompt": "p", name: value}, cwd)

    def test_the_declared_defaults_ask_for_what_a_prompt_alone_asks_for(self):
        defaults = {name: i["default"] for name, i in self.inputs.items() if "default" in i}
        self.assertEqual(sorted(defaults), ["height", "width"])
        with tempfile.TemporaryDirectory() as cwd, mock.patch.dict(os.environ, {"DOCK_IMAGE_MODEL": ""}):
            alone = check({"prompt": "p"}, cwd)[0]
            self.assertEqual(check({"prompt": "p", **defaults}, cwd)[0], alone)
        self.assertEqual((alone["width"], alone["height"]), (512, 512))
