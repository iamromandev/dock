"""LineEditor with a Dock: the box is the prompt, Tab lists go above it, the terminal is left tidy."""

import contextlib
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "tui"))

from fakesession import FakeSession, wait_until
from faketerm import FakeTerm
from src.terminal import editor as editor_mod
from src.terminal.editor import LineEditor
from src.ui.dock import Dock
from src.ui.tasks import Tasks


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

    def test_typing_draws_in_the_box_enter_echoes_the_line_and_tab_lists_above_it(self):
        with self.subTest("enter echoes the line above the box"):
            self.assertEqual(self.read(["h", "i", "enter"]), "hi")
            self.dock.hide()
            self.assertEqual([x for x in self.term.screen() if x], ["> hi"])
        with self.subTest("several matches are listed above the box"):
            self.setUp()
            with self.assertRaises(StopIteration):  # the script ends with the box still open
                self.read(["h", "tab", "tab"])  # the first completes "hel", the second lists
            self.editor._redraw()  # leaving readline took the box away
            screen = self.term.screen()
            self.assertEqual(screen[0], "help  hello")
            self.assertTrue(screen[2].startswith("│ > hel"))
            self.assertEqual(len(screen), 5)

    def test_terminal_and_box_are_restored_after_ctrl_c_ctrl_d_or_any_exception(self):
        with self.subTest("Ctrl-C mid-edit"):
            with self.assertRaises(KeyboardInterrupt):
                self.read(["a", "ctrl-c"])
            self.assertEqual(self.term.raw_depth, 0)
            self.assertIsNone(self.term.erase_region)
            self.assertEqual([x for x in self.term.screen() if x], ["> a^C"])
            with self.assertRaises(StopIteration):
                self.read(["b"])
            self.assertEqual(self.term.raw_depth, 0)
            self.assertIsNone(self.term.on_resume)
        for keys, exc in ((["a", "backspace", "ctrl-d"], EOFError), (["a", "boom"], RuntimeError)):
            with self.subTest(exc.__name__):
                self.setUp()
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

    def test_a_finishing_task_prints_above_the_line_being_typed_without_touching_it(self):
        for cols, echoed in ((80, "> ab"), (19, "dock> ab")):
            with self.subTest(cols=cols):
                self.setUp()
                self.term.cols = cols
                tasks = Tasks(self.term, lambda factory: FakeSession(factory, lambda ui, s: ui.output({"text": "hi\n"}) or 0),
                              lambda: None)
                self.dock.tasks = tasks
                tasks.start("radio", object(), "play", [])
                self.assertTrue(wait_until(lambda: not tasks.running()))
                self.assertEqual(self.read(["a", "", "b", "enter"]), "ab")  # the tick is the empty key
                self.dock.hide()
                screen = [x for x in self.term.screen() if x]
                self.assertEqual(screen[:2], ["[1] hi", "[1] done"])
                self.assertEqual(screen[2:], [echoed])
                self.assertFalse(tasks.dirty())

    def test_erase_clears_the_single_line_prompt_when_the_terminal_is_too_small_for_the_box(self):
        self.term.cols = 19
        with self.assertRaises(StopIteration):
            self.read(["a"])
        self.assertEqual(self.term.screen()[0], "dock> a")
        with self.assertRaises(StopIteration):  # a multi-line text is one row with a marker at each break
            self.read(["b", "alt-enter", "c"])
        self.assertEqual(self.term.screen()[0], "dock> b\u23cec")  # not only the row the cursor is in
        self.editor._erase()
        self.assertEqual([x for x in self.term.screen() if x], [])

    # Esc and Ctrl-C (R12)
    def test_esc_clears_a_second_esc_brings_it_back_and_ctrl_c_on_an_empty_line_ends_it(self):
        cases = (
            (["a", "alt-enter", "b", "esc", "c", "enter"], "c"),  # cleared, typed again
            (["a", "b", "esc", "esc", "enter"], "ab"),  # the second Esc undoes the clear
            (["a", "esc", "b", "backspace", "esc", "enter"], ""),  # any other key forgets what was cleared
        )
        for keys, want in cases:
            with self.subTest(keys):
                self.assertEqual(self.read(keys), want)
        with self.assertRaises(KeyboardInterrupt):
            self.read(["ctrl-c"])
        self.assertEqual(self.term.raw_depth, 0)

    # multi-line input (R11), paste (R13)
    def test_multi_line_input_and_paste(self):
        with self.subTest("alt-enter and a trailing backslash make lines, Enter submits them"):
            self.assertEqual(self.read(["a", "alt-enter", "b", "\\", "enter", "c", "enter"]), "a\nb\nc")
            self.dock.hide()
            self.assertEqual([x for x in self.term.screen() if x], ["> a", "  b", "  c"])
        with self.subTest("up and down stay inside the text before history, backspace joins"):
            self.editor.history[:] = ["old"]
            # "ab" / "cd": up from line 2 goes to line 1 (not to history), X lands after "a" (same column 1)
            self.assertEqual(self.read(["a", "b", "alt-enter", "c", "d", "left", "up", "X", "down", "Y", "enter"]), "aXb\ncdY")
            self.assertEqual(self.read(["a", "alt-enter", "backspace", "b", "enter"]), "ab")
            self.assertEqual(self.read(["up", "enter"]), "ab")  # from the first line, up reaches history
        with self.subTest("a paste is one edit and never submits"):
            self.assertEqual(self.read(["paste:x\ny", "z", "enter"]), "x\nyz")
        with self.subTest("the box shows at most ten input rows and scrolls to the cursor"):
            self.setUp()  # a fresh screen
            with self.assertRaises(StopIteration):
                self.read([k for i in range(15) for k in (str(i % 10), "alt-enter")] + ["Z"])
            self.editor._redraw()  # leaving readline took the box away
            screen = self.term.screen()
            self.assertEqual(len(screen), 10 + 2 + 1)  # rows, the borders, the status line
            self.assertTrue(screen[-3].startswith("\u2502   Z"))  # the cursor row is the last one shown
            self.assertTrue(screen[1].startswith("\u2502   6"))  # lines 0-5 scrolled out

    # Ctrl-R (R10)
    HISTORY = ["radio play 1", "help me", "radio play 2", "exit"]

    def box_text(self):
        self.editor._redraw()  # leaving readline took the box away
        return self.term.screen()[1]

    def test_ctrl_r_searches_backwards_and_enter_edits_the_match_while_esc_gives_the_line_back(self):
        self.editor.history[:] = self.HISTORY
        stuck = (
            (["ctrl-r", "r", "a"], "\u2502 (reverse-i-search)'ra': radio play 2"),  # the newest match
            (["ctrl-r", "r", "a", "ctrl-r"], "\u2502 (reverse-i-search)'ra': radio play 1"),  # an older one
            (["ctrl-r", "h", "x"], "\u2502 (failed reverse-i-search)'hx': help me"),  # a miss says so
            (["ctrl-r", "h", "x", "backspace"], "\u2502 (reverse-i-search)'h': help me"),
        )
        for keys, shown in stuck:
            with self.subTest(keys):
                with self.assertRaises(StopIteration):
                    self.read(keys)
                self.assertTrue(self.box_text().startswith(shown), self.box_text())
        with self.subTest("enter edits the match and does not run it"):
            self.assertEqual(self.read(["ctrl-r", "r", "a", "ctrl-r", "enter", "!", "enter"]), "radio play 1!")
        for key in ("esc", "ctrl-g"):
            with self.subTest(key):
                self.assertEqual(self.read(["o", "k", "ctrl-r", "r", "a", key, "enter"]), "ok")

    def test_escape_codes_in_a_paste_or_a_history_entry_never_reach_the_terminal(self):
        with self.assertRaises(StopIteration):
            self.read(["paste:a\x1b[2Jb"])
        editor = LineEditor(self.term, ["a\x1b[2Jb"], lambda line, word: [])
        editor.dock = self.dock
        feed = iter(["ctrl-r", "a"])
        with (
            mock.patch.object(editor_mod.keys, "read_key", lambda fd, t: next(feed)),
            mock.patch.object(editor_mod.keys, "pending", lambda fd: False),
            self.assertRaises(StopIteration),
        ):
            editor.readline("dock> ")
        self.assertNotIn("\x1b[2J", "".join(self.term.writes))
        self.assertIn("a\ufffd[2Jb", "".join(self.term.writes))


if __name__ == "__main__":
    unittest.main()
