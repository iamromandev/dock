"""A secret in one plugin's data folder, against the real container runtime.

The mac plugin's helper shares a token with its own container through a 0600 file in the plugin's data folder. This
proves that the plugin's container can read such a file and another plugin's container cannot. Without a runtime it
fails with one clear message (it never skips).
"""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TESTS))

import dockenv
from hostkit import isolation
from hostkit.lifecycle import Session
from hostkit.store import Store
from test_lifecycle_seams import RecordingUI

TOKEN = "token-of-the-owner"


class TokenInTheDataFolder(unittest.TestCase):
    """Two copies of the jail fixture in a throwaway DOCK_HOME: the owner of the token and another plugin."""

    @classmethod
    def setUpClass(cls):
        dockenv.require_runtime()
        cls.tmp = Path(tempfile.mkdtemp(prefix="dock-token-")).resolve()
        cls.addClassCleanup(shutil.rmtree, cls.tmp, ignore_errors=True)
        cls.store = Store(cls.tmp / "home", notice=lambda _message: None)
        cls.plugins = {}
        for name in ("owner", "other"):
            source = dockenv.plugin_copy(TESTS / "fixtures" / "jail", cls.tmp / "src", f"dev.dock.token{name}")
            cls.plugins[name] = manifest = cls.store.install(source)
            cls.addClassCleanup(dockenv.remove_image, isolation.image_tag(manifest))
        dockenv.write_config(cls.store.home, dockenv.require_runtime())
        dockenv.prebuild(cls.store.home, [m.id for m in cls.plugins.values()])

    def read(self, name: str, path: Path) -> str:
        """What the container of this plugin gets when it opens `path`."""
        work = Path(tempfile.mkdtemp(prefix="work-", dir=self.tmp))
        events: list = []
        session = Session(self.store, lambda plugin_id: RecordingUI(plugin_id, events))
        self.addCleanup(session.close)
        cwd = os.getcwd()
        os.chdir(work)
        try:
            code = session.invoke(self.plugins[name], "readcwd", [str(path)])  # an absolute path stays as it is
        finally:
            os.chdir(cwd)
        self.assertEqual(code, 0, events)
        return "".join(text for _, kind, text in events if kind == "output").strip()

    def test_only_the_plugin_it_belongs_to_can_read_it(self):
        token = self.store.data_dir(self.plugins["owner"].id) / "token"
        with os.fdopen(os.open(token, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.write(TOKEN)
        self.assertEqual(token.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.read("owner", token), TOKEN)
        self.assertEqual(self.read("other", token), "unreadable")


if __name__ == "__main__":
    unittest.main()
