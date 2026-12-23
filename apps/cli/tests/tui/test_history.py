"""The shell's history file: it survives a restart, holds at most 1000 entries, is private, and keeps multi-line entries."""

import os
import stat
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.commands import shell as shell_mod

try:
    import readline
except ImportError:
    readline = None


@unittest.skipIf(readline is None, "no readline")
class HistoryFile(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = types.SimpleNamespace(history_path=Path(tmp.name, "history"))
        self.addCleanup(readline.clear_history)

    def session(self, lines):
        """One shell session: load the file, type `lines`, save; the history the next session loads."""
        rl = shell_mod._setup_readline(self.store)
        sh = shell_mod.Shell(self.store, mock.Mock(), readline=rl)
        sh.dock = object()  # the inline editor: lines may hold newlines
        for line in lines:
            sh._remember(line)
        sh._save_history()
        loaded = shell_mod._history(rl)
        readline.clear_history()
        return loaded

    def test_entries_persist_with_newlines_and_backslashes_intact_and_the_file_is_private_and_capped(self):
        with self.subTest("multi-line entries and backslashes round-trip"):
            entries = ["radio play 2", "echo a\nb", "echo 'x\\ny'\n  two spaces \\ end", "echo a\\b"]
            self.session(entries)
            self.assertEqual(self.session([]), entries)
        with self.subTest("a one-line entry stays as typed, in either mode"):
            self.store.history_path.unlink()
            line = "plugin build C:\\new\\dir"
            rl = shell_mod._setup_readline(self.store)
            sh = shell_mod.Shell(self.store, mock.Mock(), readline=rl)  # the plain shell: no dock
            sh._remember(line)
            sh._remember("#dock-ml:x\\ny")  # a line that looks like a multi-line entry
            sh._save_history()
            readline.clear_history()
            self.assertEqual(self.session([]), [line, "#dock-ml:x\\ny"])
        with self.subTest("a new file is private from the start, and the newest 1000 entries are kept"):
            self.store.history_path.unlink()
            with mock.patch.object(os, "chmod"):
                self.session([f"cmd {i}" for i in range(1200)])
            self.assertEqual(stat.S_IMODE(os.stat(self.store.history_path).st_mode), 0o600)
            loaded = self.session([])
            self.assertEqual((len(loaded), loaded[0], loaded[-1]), (1000, "cmd 200", "cmd 1199"))
