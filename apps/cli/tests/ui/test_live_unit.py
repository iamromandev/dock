"""LiveUI without a pty: the model, the text paths and the choice of renderer. Terminal output goes to a Screen."""

import contextlib
import io
import os
import signal
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from src.terminal import keys
from src.ui import ui as ui_module
from src.ui.live import LiveUI
from screenkit import Screen


class FakeTerm:
    """What LiveUI needs of a Terminal, drawing on a Screen."""

    def __init__(self, cols=80, rows=10):
        self.screen = Screen(cols, rows)
        self.lock = threading.RLock()
        self.resized = False
        self.resized_at = 0.0
        self.fd_in = 0
        self.fg = True  # in the terminal's foreground process group
        self.erase_region = self.on_resume = None
        self.modes = []

    def foreground(self):
        return self.fg

    def write(self, s):
        self.screen.feed(s.replace("\n", "\r\n"))  # the tty's ONLCR

    def size(self):
        return self.screen.cols, self.screen.rows

    def take_resized(self):
        was, self.resized = self.resized, False
        return was

    @contextlib.contextmanager
    def _mode(self, name):
        self.modes.append(name)
        yield
        self.modes.append("/" + name)

    def quiet(self):
        return self._mode("quiet")

    def raw(self):
        return self._mode("raw")

    def cooked(self):
        return self._mode("cooked")

    def flush_input(self):
        self.modes.append("flush")


class Live(unittest.TestCase):
    def setUp(self):
        self.term = FakeTerm()
        self.ui = LiveUI("probe", False, self.term, out_is_tty=True)
        self.h = self.ui.handlers()
        self.out = io.StringIO()
        patch = mock.patch.object(sys, "stdout", self.out)
        patch.start()
        self.addCleanup(patch.stop)

    def frame(self):
        with self.ui._cv:
            self.ui._frame()

    def test_debug_log_and_eof_prompt(self):
        for check in (self._a_debug_log_is_shown_only_when_verbose, self._a_prompt_at_the_end_of_input_answers_eof):
            with self.subTest(check.__name__.strip("_")):
                self.setUp()
                check()

    def _a_debug_log_is_shown_only_when_verbose(self):
        self.h["log"](dict(level="debug", message="quiet"))
        self.assertNotIn("quiet", self.term.screen.text())
        LiveUI("probe", True, self.term, out_is_tty=True).log(dict(level="debug", message="loud"))
        self.assertIn("loud", self.term.screen.text())

    def test_end_writes_the_open_areas_once_as_plain_lines_and_nothing_else(self):
        self.ui.begin()
        self.addCleanup(self.ui.end)
        self.h["bar"](dict(id="a", label="x", percent=100, done=True))
        self.h["bar"](dict(id="b", label="y", percent=None))
        self.h["bar"](dict(id="gone", label="z", percent=5))
        self.h["clear"](dict(id="gone", kind="bar"))
        self.h["table"](dict(id="t", title="peers", columns=["a", "b"], rows=[["1", "2"]]))
        self.h["panel"](dict(id="p", title="stats", items=[["k", "v"]]))
        self.h["output"](dict(text="partial"))
        self.ui.end()
        self.assertEqual(
            self.term.screen.text().splitlines(),
            [
                "partial",
                "x  [####################]  100.0%",
                "y  …",
                "peers",
                "a  b",
                "1  2",
                "stats",
                "k  v",
            ],
        )
        self.assertTrue(self.term.screen.cursor_visible)
        self.assertEqual(self.term.modes, ["quiet", "/quiet", "flush"])

    # forms ----------------------------------------------------------------------------
    def test_a_form_without_a_terminal_on_stdin_is_asked_as_plain_lines_and_the_region_is_out_of_the_way(
        self,
    ):
        self.h["bar"](dict(id="a", label="x", percent=10))
        self.frame()
        fields = [{"name": "n", "label": "Name", "type": "text"}]
        with (
            mock.patch.object(sys, "stdin", io.StringIO("Ada\n")),
            mock.patch.object(sys, "stderr", io.StringIO()),
        ):
            self.assertEqual(self.h["form"](dict(fields=fields)), {"values": {"n": "Ada"}})
        self.assertEqual(self.term.screen.text(), "", "the region was still drawn while the form was asked")
        self.frame()
        self.assertIn("x  [##", self.term.screen.text())
        rows = {"columns": ["name"], "rows": [{"key": "k", "cells": ["a"]}]}
        with (
            mock.patch.object(sys, "stdin", io.StringIO("1\n")),
            mock.patch.object(sys, "stderr", io.StringIO()),
        ):
            self.assertEqual(self.h["pick"](rows), {"keys": ["k"]})
        self.assertEqual(self.term.screen.text(), "", "the region was still drawn while the list was asked")
        self.assertEqual(self.term.modes[-3:], ["cooked", "flush", "/cooked"])

    def test_a_live_form_answers_with_the_original_strings_while_it_shows_the_sanitised_ones(self):
        fields = [
            {
                "name": "k",
                "label": "K",
                "type": "choice",
                "choices": ["a\x1b[0m", "b\x07"],
                "default": "b\x07",
            },
            {"name": "d", "label": "D", "type": "choice", "choices": ["a\x1b[0m", "b\x07"]},
            {"name": "t", "label": "T", "type": "text", "default": "x\x1b[31m"},
            {"name": "p", "label": "P", "type": "text"},
            {"name": "s", "label": "S", "type": "text", "secret": True},
        ]

        class Tty(io.StringIO):
            def isatty(self):
                return True

        with (
            mock.patch.object(sys, "stdin", Tty()),
            mock.patch.object(self.ui, "_key", side_effect=["enter", "down", "enter", "enter", "a", "paste:b\nc", "enter", "paste:zz", "enter"]),
        ):
            answer = self.h["form"](dict(fields=fields))
        self.assertEqual(answer, {"values": {"k": "b\x07", "d": "b\x07", "t": "x\x1b[31m", "p": "ab c", "s": "zz"}})
        self.assertNotIn("\x1b[31m", self.term.screen.text())
        self.assertNotIn("zz", self.term.screen.text())  # a secret is not shown, pasted or typed

    def _a_prompt_at_the_end_of_input_answers_eof(self):
        with mock.patch("builtins.input", side_effect=EOFError):
            self.assertEqual(self.h["prompt_user"](dict(prompt="ok? ")), {"eof": True})


class Halting(unittest.TestCase):
    """Drawing stops for good when the terminal is given back (Ctrl-Z, a signal), and when the renderer fails."""

    def setUp(self):
        self.term = FakeTerm()
        self.ui = LiveUI("probe", False, self.term, out_is_tty=True)
        self.ui.begin()
        self.addCleanup(self.ui.end)

    def frame(self):
        with self.ui._cv:
            self.ui._frame()

    def test_nothing_is_drawn_after_the_region_was_erased_for_a_signal_until_the_run_resumes(self):
        self.ui.handlers()["bar"](dict(id="a", label="x", percent=10))
        self.frame()
        self.term.erase_region()  # what Terminal.restore does before it stops or ends the process
        self.assertEqual(self.term.screen.text(), "")
        self.ui.handlers()["bar"](dict(id="a", label="x", percent=20))
        self.frame()
        self.assertEqual(
            self.term.screen.text(), "", "the render thread drew after the terminal was given back"
        )
        self.term.on_resume()
        self.frame()
        self.assertIn("20.0%", self.term.screen.text())


class EscCancels(unittest.TestCase):
    """Esc while a command runs does what Ctrl-C does there: it interrupts the tty's foreground group (R12)."""

    def setUp(self):
        self.r, self.w = os.pipe()
        self.addCleanup(os.close, self.r)
        self.addCleanup(os.close, self.w)
        self.term = FakeTerm()
        self.term.fd_in = self.r
        real = os.isatty
        isatty = mock.patch.object(os, "isatty", lambda fd: fd == self.r or real(fd))
        isatty.start()
        self.addCleanup(isatty.stop)
        self.ui = LiveUI("probe", False, self.term, out_is_tty=True)
        self.hit = threading.Event()
        self.ui._interrupt = self.hit.set

    def start(self):
        self.ui.begin()
        self.addCleanup(self.ui.end)

    def test_esc_interrupts_the_run_and_other_keys_and_a_questions_esc_do_not(self):
        self.start()
        os.write(self.w, b"abc\x1b[A")  # typed ahead, an arrow key
        self.assertFalse(self.hit.wait(0.3))
        with self.ui._drawing_paused():
            os.write(self.w, b"\x1b")
            self.assertFalse(self.hit.wait(0.3))
            self.assertTrue(keys.pending(self.r), "the watcher took the question's key")
            keys.read_key(self.r, 0.5)
        os.write(self.w, b"\x1b")
        self.assertTrue(self.hit.wait(2), "Esc did not interrupt")

    def test_a_background_job_never_reads_the_tty_and_the_interrupt_goes_to_the_ttys_group(self):
        self.term.fg = False  # `dock radio play x &`: reading would stop it with SIGTTIN
        self.start()
        self.assertIsNone(self.ui._watcher)
        self.term.fg = True
        self.ui.end()
        self.start()  # foreground at the start, sent to the background later (Ctrl-Z, bg)
        self.term.fg = False
        os.write(self.w, b"\x1b")
        self.assertFalse(self.hit.wait(0.3))
        self.assertTrue(keys.pending(self.r), "the watcher read the tty from the background")
        with (
            mock.patch.object(os, "tcgetpgrp", return_value=4242) as get,
            mock.patch.object(os, "killpg") as kill,
        ):
            LiveUI._interrupt(self.ui)
        get.assert_called_once_with(self.r)
        kill.assert_called_once_with(4242, signal.SIGINT)

    def test_no_interrupt_is_sent_once_end_has_started(self):
        entered, release = threading.Event(), threading.Event()

        def slow_read_key(fd, timeout=None):
            entered.set()
            release.wait(3)
            return "esc"

        with mock.patch.object(keys, "read_key", slow_read_key):
            self.start()
            os.write(self.w, b"x")
            self.assertTrue(entered.wait(2))
            ender = threading.Thread(target=self.ui.end)
            ender.start()
            while not self.ui._stop.is_set():
                time.sleep(0.01)
            release.set()  # the Esc was read just as the run ended
            ender.join(5)
        self.assertFalse(self.hit.wait(0.2), "the run ended and the next prompt got an interrupt")


class MakeUI(unittest.TestCase):
    def test_a_terminal_gives_the_live_renderer_and_none_gives_plain(self):
        self.assertIsInstance(ui_module.make_ui("p", False, FakeTerm()), LiveUI)
        self.assertIsInstance(ui_module.make_ui("p", False), ui_module.PlainUI)


if __name__ == "__main__":
    unittest.main()
