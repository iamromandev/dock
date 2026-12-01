"""LineEditor with a Dock: the box is the prompt, Tab lists go above it, the terminal is left tidy."""

import contextlib
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "tui"))

from faketerm import FakeTerm
from src.terminal import editor as editor_mod
from src.terminal.editor import LineEditor
from src.ui.dock import Dock


class EditorTerm(FakeTerm):
    fd_in = 0
    on_resume = erase_region = None

    def __init__(self, *a):
        super().__init__(*a)
        self.raw_depth = 0

    @contextlib.contextmanager
    def raw(self):
        self.raw_depth += 1
        try:
            yield
        finally:
            self.raw_depth -= 1


class EditorWithDock(unittest.TestCase):
    def setUp(self):
        self.term = EditorTerm(80, 24)
        self.dock = Dock(self.term, lambda: "/w")
        self.editor = LineEditor(self.term, [], lambda line, word: [c for c in ("help", "hello", "exit") if c.startswith(word)])
        self.editor.dock = self.dock

    def read(self, keys):
        feed = iter(keys)
        with (
            mock.patch.object(editor_mod.keys, "read_key", lambda fd, t: next(feed)),
            mock.patch.object(editor_mod.keys, "pending", lambda fd: False),
        ):
            return self.editor.readline("dock> ")

    def test_typing_draws_in_the_box_and_enter_echoes_the_line_above_it(self):
        self.assertEqual(self.read(["h", "i", "enter"]), "hi")
        self.dock.hide()
        self.assertEqual([x for x in self.term.screen() if x], ["> hi"])

    def test_tab_lists_several_matches_above_the_box(self):
        with self.assertRaises(StopIteration):  # the script ends with the box still open
            self.read(["h", "tab", "tab"])  # the first completes "hel", the second lists
        self.editor._redraw()  # leaving readline took the box away
        screen = self.term.screen()
        self.assertEqual(screen[0], "help  hello")
        self.assertTrue(screen[2].startswith("│ > hel"))
        self.assertEqual(len(screen), 5)

    def test_terminal_state_is_restored_after_an_exception_mid_edit(self):
        with self.assertRaises(KeyboardInterrupt):
            self.read(["a", "ctrl-c"])
        self.assertEqual(self.term.raw_depth, 0)
        self.assertIsNone(self.term.erase_region)
        self.assertEqual([x for x in self.term.screen() if x], ["> a^C"])
        with self.assertRaises(StopIteration):
            self.read(["b"])
        self.assertEqual(self.term.raw_depth, 0)
        self.assertIsNone(self.term.on_resume)

    def test_the_box_is_gone_after_ctrl_d_and_after_any_other_exception(self):
        for keys, exc in ((["a", "backspace", "ctrl-d"], EOFError), (["a", "boom"], RuntimeError)):
            with self.subTest(exc.__name__):
                feed = iter(keys)

                def read_key(fd, t):
                    key = next(feed)
                    if key == "boom":
                        raise RuntimeError
                    return key

                with (
                    mock.patch.object(editor_mod.keys, "read_key", read_key),
                    mock.patch.object(editor_mod.keys, "pending", lambda fd: False),
                    self.assertRaises(exc),
                ):
                    self.editor.readline("dock> ")
                self.assertEqual([x for x in self.term.screen() if x], [])

    def test_erase_clears_the_single_line_prompt_when_the_terminal_is_too_small_for_the_box(self):
        self.term.cols = 19
        with self.assertRaises(StopIteration):
            self.read(["a"])
        self.assertEqual(self.term.screen()[0], "dock> a")
        self.editor._erase()
        self.assertEqual([x for x in self.term.screen() if x], [])


if __name__ == "__main__":
    unittest.main()
