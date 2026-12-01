"""src.terminal.keys.read_key: bytes from a terminal in, key names out."""

import os
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from src.terminal import keys as keys_mod
from src.terminal.keys import read_key


class ReadKey(unittest.TestCase):
    def keys(self, data: bytes, n: int | None = None) -> list[str]:
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        def feed():  # a pipe holds 64 KB: a bigger paste is written while it is read
            os.write(w, data)
            os.close(w)

        threading.Thread(target=feed, daemon=True).start()
        out = []
        while n is None or len(out) < n:
            key = read_key(r, timeout=0.5)
            if key in ("", "eof"):
                break
            out.append(key)
        return out

    def test_names_and_bad_input(self):
        with self.subTest("bad input is dropped and reading goes on"):
            self.assertEqual(self.keys(b"\xffa\xc3"), ["a"])  # invalid utf-8 is not fatal
            self.assertEqual(self.keys(b"\x1b[99~x\x1b[201~y\x1b[?1;2cz"), ["x", "y", "z"])  # unknown sequences
        with self.subTest("alt-enter and the search keys"):
            self.assertEqual(self.keys(b"\x1b\r\x1b\n\x12\x07"), ["alt-enter", "alt-enter", "ctrl-r", "ctrl-g"])

    def test_a_sequence_split_over_two_reads_is_one_key_and_a_lone_esc_is_esc(self):
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        os.write(w, b"\x1b")
        threading.Timer(0.1, os.write, (w, b"[A")).start()  # a slow link: the rest comes 100 ms later
        self.assertEqual(read_key(r, timeout=1), "up")
        os.write(w, b"\x1b")
        self.assertEqual(read_key(r, timeout=1), "esc")

    def test_paste(self):
        with self.subTest("one key with controls stripped"):
            data = b"\x1b[200~ab\r\ncd\te\x01\x1b[Af\rg\x1b[201~x"
            self.assertEqual(self.keys(data), ["paste:ab\ncd e[Af\ng", "x"])
        with self.subTest("cut at 64 KB, the end is still consumed"):
            got = self.keys(b"\x1b[200~" + b"a" * 70000 + b"\x1b[201~z")
            self.assertEqual([len(got[0]), got[1]], [len("paste:") + 65536, "z"])
        with self.subTest("a megabyte is read in chunks, fast"):
            start = time.monotonic()
            got = self.keys(b"\x1b[200~" + b"a\n" * 500_000 + b"\x1b[201~z")
            self.assertEqual((len(got[0]), got[1]), (len("paste:") + 65536, "z"))
            self.assertLess(time.monotonic() - start, 1.5)
        with self.subTest("a stalled paste goes on being a paste, never keys or Enter"):
            r, w = os.pipe()
            self.addCleanup(os.close, r)
            self.addCleanup(os.close, w)
            with mock.patch.object(keys_mod, "PASTE_WAIT", 0.1):
                os.write(w, b"\x1b[200~ab")
                self.assertEqual(read_key(r, timeout=0.05), "")  # the sender stalls
                os.write(w, b"cd\nef\x1b[2")
                self.assertEqual(read_key(r, timeout=0.2), "")  # still no end
                os.write(w, b"01~x")
                self.assertEqual([read_key(r, timeout=0.5), read_key(r, timeout=0.5)], ["paste:abcd\nef", "x"])
        with self.subTest("Ctrl-C ends a paste whose end never comes; the paste is dropped"):
            r, w = os.pipe()
            self.addCleanup(os.close, r)
            self.addCleanup(os.close, w)
            with mock.patch.object(keys_mod, "PASTE_WAIT", 0.1):
                os.write(w, b"\x1b[200~rm -rf x\n")
                self.assertEqual(read_key(r, timeout=0.05), "")  # the end marker never comes
                os.write(w, b"\x03y")
                self.assertEqual([read_key(r, timeout=0.5), read_key(r, timeout=0.5)], ["ctrl-c", "y"])


if __name__ == "__main__":
    unittest.main()
