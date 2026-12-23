"""[server] in plugin.toml: what is accepted and what is refused. No runtime needed."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hostkit.manifest import Manifest, ManifestError

BASE = """\
id = "dev.dock.sample"
version = "1.2.3"
api_version = "2"
description = "x"

[run]
container = { cmd = "python3", args = ["/plugin/main.py"] }

[[commands]]
name = "go"
"""


def load(server: str) -> Manifest:
    root = Path(tempfile.mkdtemp(prefix="dock-mserver-"))
    (root / "plugin.toml").write_text(BASE + ("\n[server]\n" + server if server else ""))
    (root / "Dockerfile").write_text("FROM scratch\n")
    return Manifest.load(root)


class ServerTable(unittest.TestCase):
    def test_valid_and_defaults(self):
        m = load('cmd = "uv"\nargs = ["run", "a b"]\nport = 7864\n')
        self.assertEqual((m.server.cmd, m.server.args, m.server.port), ("uv", ("run", "a b"), 7864))
        self.assertEqual((m.server.health, m.server.start_timeout), ("/health", 60))
        self.assertEqual(m.server.key(), "uv run 'a b' :7864")
        self.assertIsNone(load("").server)

    def test_local_only_is_read_defaults_to_false_and_is_not_part_of_the_approved_key(self):
        plain = load('cmd = "a"\nport = 2000\n').server
        local = load('cmd = "a"\nport = 2000\nlocal_only = true\n').server
        self.assertEqual((plain.local_only, local.local_only), (False, True))
        self.assertEqual(local.key(), plain.key())

    def test_relative_cmd_path_is_valid(self):
        self.assertEqual(load('cmd = "bin/serve"\nport = 2000\n').server.cmd, "bin/serve")

    def test_refused_forms_name_the_field(self):
        cases = (
            ("unknown key", 'cmd = "a"\nport = 2000\nshell = true\n', "shell"),
            ("no cmd", "port = 2000\n", "cmd"),
            ("absolute cmd", 'cmd = "/bin/sh"\nport = 2000\n', "cmd"),
            ("dotdot cmd", 'cmd = "../x/serve"\nport = 2000\n', "cmd"),
            ("bad bare cmd", 'cmd = "a;b"\nport = 2000\n', "cmd"),
            ("args not list", 'cmd = "a"\nargs = "x"\nport = 2000\n', "args"),
            ("args not str", 'cmd = "a"\nargs = [1]\nport = 2000\n', "args"),
            ("no port", 'cmd = "a"\n', "port"),
            ("bool port", 'cmd = "a"\nport = true\n', "port"),
            ("low port", 'cmd = "a"\nport = 80\n', "port"),
            ("high port", 'cmd = "a"\nport = 65536\n', "port"),
            ("health no slash", 'cmd = "a"\nport = 2000\nhealth = "h"\n', "health"),
            ("health query", 'cmd = "a"\nport = 2000\nhealth = "/h?x=1"\n', "health"),
            ("health non-ascii", 'cmd = "a"\nport = 2000\nhealth = "/h\u00e9"\n', "health"),
            ("health control", 'cmd = "a"\nport = 2000\nhealth = "/h\\u0001"\n', "health"),
            ("health space", 'cmd = "a"\nport = 2000\nhealth = "/h x"\n', "health"),
            ("timeout zero", 'cmd = "a"\nport = 2000\nstart_timeout = 0\n', "start_timeout"),
            ("timeout bool", 'cmd = "a"\nport = 2000\nstart_timeout = true\n', "start_timeout"),
            ("timeout huge", 'cmd = "a"\nport = 2000\nstart_timeout = 1801\n', "start_timeout"),
            ("local_only not bool", 'cmd = "a"\nport = 2000\nlocal_only = 1\n', "'local_only' must be true or false"),
        )
        for name, text, field in cases:
            with self.subTest(name), self.assertRaises(ManifestError) as cm:
                load(text)
            self.assertIn(field, str(cm.exception), name)


class UsesServers(unittest.TestCase):
    def load(self, line: str) -> Manifest:
        root = Path(tempfile.mkdtemp(prefix="dock-muses-"))
        (root / "plugin.toml").write_text(line + "\n" + BASE)
        (root / "Dockerfile").write_text("FROM scratch\n")
        return Manifest.load(root)

    def test_valid_and_default(self):
        self.assertEqual(
            self.load('uses_servers = ["dev.dock.a", "b.c"]').uses_servers, ("dev.dock.a", "b.c")
        )
        self.assertEqual(self.load("").uses_servers, ())

    def test_refused_forms_name_the_field(self):
        cases = (
            ("not a list", 'uses_servers = "dev.dock.a"'),
            ("non-str", "uses_servers = [1]"),
            ("bad id", 'uses_servers = ["../x"]'),
            ("self id", 'uses_servers = ["dev.dock.sample"]'),
            ("duplicate", 'uses_servers = ["a.b", "a.b"]'),
        )
        for name, line in cases:
            with self.subTest(name), self.assertRaises(ManifestError) as cm:
                self.load(line)
            self.assertIn("uses_servers", str(cm.exception), name)


if __name__ == "__main__":
    unittest.main()
