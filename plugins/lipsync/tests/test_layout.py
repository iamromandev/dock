"""The plugin's modules live in src/<group>/, with no package named after the plugin."""

import importlib
import importlib.util
import tomllib
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent
SRC = PLUGIN / "src"
GROUPS = ("clients", "commands", "files", "media", "work")


class LayoutTest(unittest.TestCase):
    def test_each_group_resolves_under_src(self):
        for group in GROUPS:
            spec = importlib.util.find_spec(group)
            assert spec is not None and spec.origin is not None, group
            self.assertTrue(Path(spec.origin).resolve().is_relative_to(SRC / group), (group, spec.origin))

    def test_no_package_named_after_the_plugin(self):
        with self.assertRaises(ModuleNotFoundError):
            importlib.import_module("lipsynccore")

    def test_manifest_declares_the_host_server_on_its_port_and_the_container_default_url_matches(self):
        m = tomllib.loads((PLUGIN / "plugin.toml").read_text())
        self.assertEqual(
            (m["server"]["port"], m["server"]["cmd"], m["server"]["start_timeout"]), (7869, "uv", 1800)
        )
        for path in (PLUGIN / "server" / "pyproject.toml", PLUGIN / "server" / "src" / "serve.py"):
            self.assertTrue(path.is_file(), path)  # the [server] args resolve from the plugin folder
        from commands import run

        self.assertEqual(run.DEFAULT_URL, f"http://host.docker.internal:{m['server']['port']}")

    def test_manifest_command_takes_video_audio_and_output_and_only_the_three_permissions(self):
        m = tomllib.loads((PLUGIN / "plugin.toml").read_text())
        inputs = {i["name"]: i for i in m["commands"][0]["inputs"]}
        self.assertEqual(sorted(inputs), ["audio", "output", "video"])
        self.assertTrue(
            inputs["video"]["required"]
            and inputs["audio"]["required"]
            and inputs["audio"]["flag"] == "--audio"
        )
        self.assertEqual(sorted(m["capabilities"]["permissions"]), ["fs:read:in", "fs:write:cwd", "network"])

    def test_a_flow_step_using_lipsync_validates_with_hostkit_and_a_wrong_input_does_not(self):
        import sys

        hostkit = PLUGIN.parent.parent / "packages" / "py" / "hostkit" / "src"
        sys.path.insert(0, str(hostkit))  # stdlib only: the code that checks flows in production
        try:
            flow = importlib.import_module("hostkit.flow")
            manifest = importlib.import_module("hostkit.manifest").Manifest.load(PLUGIN)
        finally:
            sys.path.remove(str(hostkit))

        class Store:
            def get(self, plugin):
                return manifest

        def check(**inputs):
            step = flow.Step("dev.dock.lipsync", "lipsync", inputs)
            return flow.check(flow.Flow({}, (step,)), Store())

        self.assertEqual(check(video="{work}/v.mp4", audio="dub.wav"), [])
        self.assertTrue(check(video="v.mp4", clip="x.wav"))  # an input lipsync does not have
