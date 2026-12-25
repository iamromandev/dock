"""The plugin's modules live in src/<group>/, its manifest asks for no more than it needs, and the two lists of pinned
packages agree."""

import importlib.util
import re
import tomllib
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
SRC = PLUGIN / "src"
GROUPS = ("commands", "files", "image", "text", "work")


class LayoutTest(unittest.TestCase):
    def test_each_group_resolves_under_src_and_none_is_named_after_the_plugin(self):
        for group in GROUPS:
            spec = importlib.util.find_spec(group)
            assert spec is not None and spec.origin is not None, group
            self.assertTrue(Path(spec.origin).resolve().is_relative_to(SRC / group), (group, spec.origin))
        self.assertIsNone(importlib.util.find_spec("describe"))

    def test_the_manifest_has_three_permissions_and_every_option(self):  # AC20
        manifest = tomllib.loads((PLUGIN / "plugin.toml").read_text())
        self.assertEqual(manifest["capabilities"], {"permissions": ["llm", "fs:read:in", "fs:write:cwd"],
                                                    "env": ["DOCK_DESCRIBE_MAX_FILES"]})
        self.assertNotIn("server", manifest)
        [command] = manifest["commands"]
        self.assertEqual({item["name"]: item["type"] for item in command["inputs"]},
                         {"files": "list", "subfolders": "bool", "model": "string", "output": "string", "forget": "bool"})

    def test_both_lock_files_pin_the_same_versions(self):
        locked = {p["name"]: p["version"] for p in tomllib.loads((PLUGIN / "uv.lock").read_text())["package"]}
        pinned = dict(re.findall(r"^([\w-]+)==(\S+)", (PLUGIN / "requirements.txt").read_text(), re.M))
        self.assertEqual(sorted(pinned), ["pillow", "pillow-heif"])
        self.assertEqual(pinned, {name: locked[name] for name in pinned})


if __name__ == "__main__":
    unittest.main()
