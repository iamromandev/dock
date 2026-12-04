"""The plugin's modules live in src/<group>/, and the manifest and image match what the plan promises."""

import importlib
import importlib.util
import tomllib
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
SRC = PLUGIN / "src"
GROUPS = ("commands", "scenes", "clients", "media")


class LayoutTest(unittest.TestCase):
    def test_each_group_resolves_under_src(self):
        for group in GROUPS:
            spec = importlib.util.find_spec(group)
            assert spec is not None and spec.origin is not None, group
            self.assertTrue(Path(spec.origin).resolve().is_relative_to(SRC / group), (group, spec.origin))

    def test_no_package_named_after_the_plugin(self):
        with self.assertRaises(ModuleNotFoundError):
            importlib.import_module("videocore")

    def test_manifest_asks_only_for_what_it_needs(self):
        m = tomllib.loads((PLUGIN / "plugin.toml").read_text())
        self.assertEqual(m["id"], "dev.dock.video")
        self.assertEqual(m["capabilities"]["permissions"], ["network", "fs:read:in", "fs:write:cwd"])
        self.assertEqual(
            m["capabilities"]["env"],
            ["DOCK_IMAGE_URL", "DOCK_IMAGE_MODEL", "DOCK_NARRATE_URL", "DOCK_NARRATE_MODEL",
             "DOCK_VIDEO_MAX_BYTES", "DOCK_VIDEO_MAX_SECONDS"],
        )
        cmd = m["commands"][0]
        self.assertEqual(cmd["name"], "video")
        self.assertEqual([i["name"] for i in cmd["inputs"]], ["file", "voice", "size", "quality", "music", "output", "max_seconds"])
        self.assertIn({"name": "quality", "type": "string", "flag": "--quality"}, cmd["inputs"])
        self.assertIn("[--quality fast|full]", cmd["summary"])
        self.assertEqual(m["version"], "0.4.0")
        self.assertIn("[--music file.wav]", cmd["summary"])
        self.assertEqual(m["uses_servers"], ["dev.dock.image", "dev.dock.narrate"])

    def test_dockerfile_has_python_3_15_2_ffmpeg_and_plugkit(self):
        text = (PLUGIN / "Dockerfile").read_text()
        self.assertTrue(text.startswith("FROM python:3.15.2-slim"))
        self.assertIn("ffmpeg", text)
        self.assertIn("COPY plugkit/ /plugin/plugkit/", text)
