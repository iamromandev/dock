"""src.ui.dock: the input box and status bar (pure layout, then the Dock on a fake terminal)."""

import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "tui"))

from faketerm import FakeTerm
from src.terminal.textwidth import width
from src.ui.dock import Dock, box_lines, status_line

HOSTILE = "a\x1b]0;x\x07b\x1b[2Jc"


class Layout(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.dict(os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("NO_COLOR", None)

    def test_box_and_status_layout(self):
        for check in (self._box_rows_are_exactly_cols_wide_at_every_width, self._box_has_a_border_and_the_prompt, self._hostile_text_never_puts_an_escape_in_the_box_or_status, self._status_line_is_never_wider_than_the_terminal_and_is_dim):
            with self.subTest(check.__name__.strip("_")):
                self.setUp()
                check()

    def _box_rows_are_exactly_cols_wide_at_every_width(self):
        for cols in (20, 80, 200):
            for text in ("", "hello", "x" * 500, "日本語" * 40):
                rows, (r, c) = box_lines("> ", [text], cols, len(text))
                with self.subTest(cols=cols, text=text[:6]):
                    self.assertEqual([width(x) for x in rows], [cols] * 3)
                    self.assertEqual(r, 1)
                    self.assertLess(c, cols - 1)

    def _box_has_a_border_and_the_prompt(self):
        rows, (r, c) = box_lines("> ", ["hi"], 20, 1)
        self.assertEqual(rows[0], "╭" + "─" * 18 + "╮")
        self.assertTrue(rows[1].startswith("│ > hi") and rows[1].endswith(" │"))
        self.assertEqual(rows[2], "╰" + "─" * 18 + "╯")
        self.assertEqual(c, 2 + 2 + 1)  # border, prompt, one character

    def _hostile_text_never_puts_an_escape_in_the_box_or_status(self):
        rows, _ = box_lines("> ", [HOSTILE], 80, 3)
        line = status_line(HOSTILE, HOSTILE, HOSTILE, 80)
        for s in (*rows, line.replace("\x1b[2m", "").replace("\x1b[0m", "")):
            self.assertNotIn("\x1b", s)
            self.assertNotIn("\x07", s)

    def _status_line_is_never_wider_than_the_terminal_and_is_dim(self):
        for cols in (20, 80, 200):
            for cwd in ("~", "~/" + "deep/" * 50, "/日本語" * 30):
                s = status_line(cwd, "running search", "/help", cols)
                with self.subTest(cols=cols):
                    self.assertLessEqual(width(s.replace("\x1b[2m", "").replace("\x1b[0m", "")), cols)
                    self.assertTrue(s.startswith("\x1b[2m"))
        with mock.patch.dict(os.environ, {"NO_COLOR": "1"}):
            self.assertNotIn("\x1b", status_line("~", "idle", "/help", 80))
        self.assertEqual(status_line("~", "idle", "/help", 80).replace("\x1b[2m", "").replace("\x1b[0m", ""),
                         "~ · idle · /help")


class DockOnTerminal(unittest.TestCase):
    def setUp(self):
        self.term = FakeTerm(100, 30)
        self.dock = Dock(self.term, lambda: "/work")

    def test_output_above_and_box_below(self):
        for check in (self._output_goes_above_the_box_and_stays_when_the_box_is_hidden, self._box_and_status_are_the_last_rows_with_the_cursor_on_the_input):
            with self.subTest(check.__name__.strip("_")):
                self.setUp()
                check()

    def _output_goes_above_the_box_and_stays_when_the_box_is_hidden(self):
        self.dock.draw("> ", ["ab"], 2)
        self.dock.print_above("line one\nline two\n")
        self.dock.draw("> ", ["ab"], 2)
        self.dock.hide()
        self.assertEqual([x for x in self.term.screen() if x], ["line one", "line two"])

    def _box_and_status_are_the_last_rows_with_the_cursor_on_the_input(self):
        self.dock.draw("> ", ["ab"], 2)
        self.dock.draw("> ", ["abc"], 3)  # a second draw must climb over the first
        screen = self.term.screen()
        self.assertEqual(len(screen), 4)
        self.assertTrue(screen[1].startswith("│ > abc"))
        self.assertEqual(screen[3], "/work · idle · /help")
        self.assertEqual((self.term.row, self.term.col), (1, 2 + 2 + 3))

    def test_resize_narrower_leaves_no_old_rows_or_border(self):
        for check in (self._resize_narrower_leaves_no_old_rows, self._resize_narrower_leaves_no_border_when_the_cursor_lands_on_the_last_reflowed_row):
            with self.subTest(check.__name__.strip("_")):
                self.setUp()
                check()

    def _resize_narrower_leaves_no_old_rows(self):
        self.dock.draw("> ", ["ab"], 2)
        self.term.resize(60)
        self.dock.draw("> ", ["ab"], 2)
        screen = self.term.screen()
        self.assertEqual(len(screen), 4)
        self.assertEqual([width(x) for x in screen[:3]], [60] * 3)

    def _resize_narrower_leaves_no_border_when_the_cursor_lands_on_the_last_reflowed_row(self):
        term = FakeTerm(118, 30, cursor_to_line_end=True)
        dock = Dock(term, lambda: "/work")
        dock.draw("> ", ["ab"], 2)
        term.resize(86)
        dock.draw("> ", ["ab"], 2)
        screen = term.screen()
        self.assertEqual(len(screen), 4)
        self.assertEqual([width(x) for x in screen[:3]], [86] * 3)

    def test_status_and_fit(self):
        for check in (self._status_shows_the_state_and_the_home_as_a_tilde, self._fits_needs_20_columns_and_5_rows):
            with self.subTest(check.__name__.strip("_")):
                self.setUp()
                check()

    def _status_shows_the_state_and_the_home_as_a_tilde(self):
        home = os.path.expanduser("~")
        dock = Dock(self.term, lambda: home + "/p")
        dock.state = "running search"
        dock.draw("> ", [""], 0)
        self.assertIn("~/p · running search · /help", self.term.screen()[-1])

    def _fits_needs_20_columns_and_5_rows(self):
        self.assertTrue(self.dock.fits())
        for size in ((19, 30), (100, 4)):
            self.term.cols, self.term.rows = size
            self.assertFalse(self.dock.fits())

    def test_full_redraw_at_200x60_takes_under_50_ms(self):
        term = FakeTerm(200, 60)
        dock = Dock(term, lambda: "/work")
        dock.draw("> ", ["x" * 150], 150)
        best = 1.0
        for _ in range(7):  # the best run: a loaded CI machine slows some, not all
            start = time.perf_counter()
            dock.draw("> ", ["y" * 150], 150)
            best = min(best, time.perf_counter() - start)
        self.assertLess(best, 0.05)

    def test_drawing_after_text_and_after_a_clear(self):
        for check in (self._text_without_a_final_newline_is_not_overwritten_by_the_next_draw, self._clear_screen_puts_the_next_box_on_the_last_rows):
            with self.subTest(check.__name__.strip("_")):
                self.setUp()
                check()

    def _text_without_a_final_newline_is_not_overwritten_by_the_next_draw(self):
        self.dock.print_above("partial")
        self.dock.draw("> ", [""], 0)
        self.assertEqual(self.term.screen()[0], "partial")

    def _clear_screen_puts_the_next_box_on_the_last_rows(self):
        self.dock.draw("> ", ["ab"], 2)
        self.dock.clear_screen()
        self.dock.draw("> ", ["ab"], 2)
        screen = self.term.screen()
        self.assertEqual(len(screen), 30)
        self.assertTrue(screen[-3].startswith("│ > ab"))
        self.assertIn("idle", screen[-1])

    def test_hide_does_not_block_for_ever_on_a_lock_held_elsewhere(self):
        import threading

        self.dock.draw("> ", ["ab"], 2)
        held, release = threading.Event(), threading.Event()

        def holder():
            with self.term.lock:
                held.set()
                release.wait(5)

        threading.Thread(target=holder, daemon=True).start()
        held.wait(5)
        worker = threading.Thread(target=self.dock.hide, daemon=True)
        worker.start()
        worker.join(2)
        alive = worker.is_alive()
        release.set()
        worker.join(2)
        self.assertFalse(alive, "hide waited for the lock")
        self.assertEqual([x for x in self.term.screen() if x], [])


if __name__ == "__main__":
    unittest.main()
