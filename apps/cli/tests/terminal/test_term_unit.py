"""src.terminal.term.Terminal without a pty: the parts that do not need a terminal."""

import os
import signal
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.terminal.term import PASTE_OFF, PASTE_ON, SHOW_CURSOR, Terminal


@unittest.skipUnless(hasattr(signal, "SIGTSTP"), "needs a POSIX terminal")
class TerminalWithoutATty(unittest.TestCase):
    def setUp(self):
        self.r, self.w = os.pipe()
        self.addCleanup(os.close, self.r)
        self.addCleanup(os.close, self.w)
        self.null = os.open(os.devnull, os.O_RDONLY)
        self.addCleanup(os.close, self.null)
        self.term = Terminal(fd_in=self.null, fd_out=self.w)  # stdin is no terminal: modes do nothing

    def written(self):
        os.set_blocking(self.r, False)
        try:
            return os.read(self.r, 65536).decode()
        except BlockingIOError:
            return ""

    def test_size_falls_back_and_a_write_to_a_closed_terminal_is_not_an_error(self):
        with self.subTest("size"):
            self.assertEqual(self.term.size(), (80, 24))  # the output is no terminal
        with self.subTest("write"):
            Terminal(fd_in=self.null, fd_out=self.null).write("hello")  # a read-only fd: every write fails

    def test_modes_do_nothing_and_do_not_fail_without_a_terminal(self):
        self.term.install()
        self.addCleanup(self.term.close)
        with self.term.raw(), self.term.quiet(), self.term.cooked():
            pass
        self.term.flush_input()

    def test_restore_does_not_wait_for_ever_for_a_lock_another_thread_holds(self):
        """A signal handler runs restore() on the main thread while the renderer may hold the lock."""
        held, release = threading.Event(), threading.Event()

        def holder():
            with self.term.lock:
                held.set()
                release.wait(10)

        h = threading.Thread(target=holder, daemon=True)
        h.start()
        held.wait(5)
        self.term.erase_region = lambda: self.term.write("<erased>")
        t = threading.Thread(target=self.term.restore, daemon=True)
        t.start()
        t.join(3)
        stuck = t.is_alive()
        release.set()
        h.join(5)
        t.join(5)
        self.assertFalse(stuck, "restore() blocked on the lock")
        self.assertEqual(self.written(), "<erased>" + PASTE_OFF + SHOW_CURSOR)

    def test_bracketed_paste_is_on_only_while_keys_are_read_raw_and_only_for_a_terminal(self):
        real = os.isatty
        isatty = mock.patch.object(os, "isatty", lambda fd: fd == self.null or real(fd))
        isatty.start()
        self.addCleanup(isatty.stop)
        self.term.install()
        self.addCleanup(self.term.close)
        self.assertEqual(self.written(), "")  # cooked between prompts: a child or input() never gets the markers
        with self.term.quiet():
            self.assertEqual(self.written(), "")
            with self.term.raw():  # the editor or a form
                self.assertEqual(self.written(), PASTE_ON)
                self.term.restore()  # Ctrl-Z ...
                self.assertEqual(self.written(), PASTE_OFF + SHOW_CURSOR)
                self.term._continued(signal.SIGCONT, None)  # ... and `fg`
                self.assertEqual(self.written(), PASTE_ON)
                with self.term.cooked():  # input() in a prompt
                    self.assertEqual(self.written(), PASTE_OFF)
                self.assertEqual(self.written(), PASTE_ON)
            self.assertEqual(self.written(), PASTE_OFF)
        self.term.close()
        self.assertEqual(self.written(), PASTE_OFF + SHOW_CURSOR)
        isatty.stop()
        with self.subTest("stdin is not a terminal"):
            self.term.install()
            with self.term.raw():
                pass
            self.assertEqual(self.written(), "")

    def test_close_gives_back_the_excepthook_and_the_handlers(self):
        before_hook = sys.excepthook
        before = signal.getsignal(signal.SIGTERM)
        self.term.install()
        self.assertNotEqual(sys.excepthook, before_hook)
        self.term.close()
        self.assertEqual(sys.excepthook, before_hook)
        self.assertEqual(signal.getsignal(signal.SIGTERM), before)


if __name__ == "__main__":
    unittest.main()
