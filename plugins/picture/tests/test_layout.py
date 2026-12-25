"""The plugin's modules live in src/<group>/, its manifest offers every option and asks for no more than it needs, and
the two lists of pinned packages agree."""

import importlib.util
import re
import tomllib
import unittest
from pathlib import Path

from commands.options import ACTIONS, TAKEN_BY

PLUGIN = Path(__file__).resolve().parent.parent
SRC = PLUGIN / "src"
GROUPS = ("commands", "files", "image", "work")


class LayoutTest(unittest.TestCase):
    def test_each_group_resolves_under_src_and_none_is_named_after_the_plugin(self):
        for group in GROUPS:
            spec = importlib.util.find_spec(group)
            assert spec is not None and spec.origin is not None, group
            self.assertTrue(Path(spec.origin).resolve().is_relative_to(SRC / group), (group, spec.origin))
        self.assertIsNone(importlib.util.find_spec("picture"))

    def test_the_manifest_has_two_permissions_and_every_option(self):  # AC21, AC24
        manifest = tomllib.loads((PLUGIN / "plugin.toml").read_text())
        self.assertEqual(manifest["capabilities"], {"permissions": ["fs:read:in", "fs:write:cwd"],
                                                    "env": ["DOCK_PICTURE_MAX_FILES"]})
        self.assertNotIn("server", manifest)
        [command] = manifest["commands"]
        inputs = {item["name"]: item for item in command["inputs"]}
        self.assertEqual(list(inputs), ["action", "files", "to", "quality", "under", "size", "shape", "box", "turn", "enlarge",
                                        "keep-metadata", "subfolders", "out"])
        self.assertEqual(set(inputs) - {"action", "files"}, set(TAKEN_BY))
        for name in TAKEN_BY:
            kind = "bool" if name in ("enlarge", "keep-metadata", "subfolders") else "int" if name == "turn" else "string"
            self.assertEqual((inputs[name]["flag"], inputs[name]["type"]), (f"--{name}", kind))
            self.assertIn(f"--{name}" if name != "out" else "-o", command["summary"])
        self.assertEqual([action for action in ACTIONS if action not in command["summary"]], [])

    def test_both_lock_files_pin_the_same_versions(self):
        locked = {p["name"]: p["version"] for p in tomllib.loads((PLUGIN / "uv.lock").read_text())["package"]}
        pinned = dict(re.findall(r"^([\w-]+)==(\S+)", (PLUGIN / "requirements.txt").read_text(), re.M))
        self.assertEqual(sorted(pinned), ["pillow", "pillow-heif"])
        self.assertEqual(pinned, {name: locked[name] for name in pinned})


if __name__ == "__main__":
    unittest.main()
