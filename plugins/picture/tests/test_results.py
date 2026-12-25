"""Where results go: new names only, and nothing left after a run that ends badly."""

import errno
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from files.results import Results
from plugkit.cancel import Call, Cancelled, Failure


class Out(unittest.TestCase):
    def setUp(self):
        self.out = Path(tempfile.mkdtemp(prefix="dock-picture-")).resolve()
        self.addCleanup(shutil.rmtree, self.out)
        self.call = Call()

    def write(self, results, sub="", stem="photo", ext="jpg", data=b"new"):
        part, fd = results.part()
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        return results.publish(part, sub, stem, ext)

    def listing(self):
        return sorted(p.relative_to(self.out).as_posix() for p in self.out.rglob("*"))

    def test_a_taken_name_gets_the_next_number(self):
        (self.out / "photo.jpg").write_bytes(b"old")
        with Results(str(self.out), self.call) as results:
            first = self.write(results)
            second = self.write(results)
        self.assertEqual((first, second), (str(self.out / "photo-2.jpg"), str(self.out / "photo-3.jpg")))
        self.assertEqual((self.out / "photo.jpg").read_bytes(), b"old")
        self.assertEqual(self.listing(), ["photo-2.jpg", "photo-3.jpg", "photo.jpg"])

    def test_a_name_taken_just_before_the_link_is_not_replaced(self):
        real = os.link

        def late(part, path, **options):
            if path.endswith("/photo.jpg"):
                Path(path).write_bytes(b"theirs")
            real(part, path, **options)

        with mock.patch("os.link", late), Results(str(self.out), self.call) as results:
            got = self.write(results)
        self.assertEqual(got, str(self.out / "photo-2.jpg"))
        self.assertEqual((self.out / "photo.jpg").read_bytes(), b"theirs")

    def test_a_part_is_hidden_and_drop_removes_it(self):
        with Results(str(self.out), self.call) as results:
            part, fd = results.part()
            os.close(fd)
            self.assertTrue(os.path.basename(part).startswith("."))
            results.drop(part)
        self.assertEqual(self.listing(), [])

    def test_results_go_into_a_new_folder_with_their_subfolders(self):
        (self.out / "set").mkdir()
        with Results(str(self.out), self.call) as results:
            results.folder("set")
            a = self.write(results, stem="a")
            b = self.write(results, sub="x/y", stem="b")
            c = self.write(results, sub="x/y", stem="c")
        self.assertEqual([a, b, c], [str(self.out / "set-2" / n) for n in ("a.jpg", "x/y/b.jpg", "x/y/c.jpg")])
        self.assertEqual(list((self.out / "set").iterdir()), [])

    def test_a_link_in_the_way_of_a_subfolder_is_not_followed(self):
        elsewhere = self.out / "elsewhere"
        elsewhere.mkdir()
        with Results(str(self.out), self.call) as results:
            results.folder("set")
            os.symlink(elsewhere, self.out / "set" / "x")
            got = self.write(results, sub="x", stem="a")
        self.assertEqual(got, str(self.out / "set" / "x-2" / "a.jpg"))
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_a_full_disk_ends_the_run_and_leaves_the_out_folder_as_it_was(self):
        (self.out / "keep.jpg").write_bytes(b"old")
        real, calls = os.link, []

        def full(part, path, **options):
            calls.append(path)
            if len(calls) > 2:
                raise OSError(errno.ENOSPC if len(calls) == 3 else errno.EDQUOT, "full")
            real(part, path, **options)

        with mock.patch("os.link", full):
            for first in (True, False):
                with self.subTest(first=first), self.assertRaises(Failure) as caught:
                    with Results(str(self.out), self.call) as results:
                        results.folder("set")
                        for n in range(3 if first else 1):
                            self.write(results, sub="x", stem=str(n))
                self.assertIn("disk is full", str(caught.exception))
                self.assertEqual(self.listing(), ["keep.jpg"])

    def test_any_exception_discards_this_run_and_nothing_else(self):
        (self.out / "photo.jpg").write_bytes(b"old")
        with self.assertRaises(KeyboardInterrupt), Results(str(self.out), self.call) as results:
            self.write(results)
            _, fd = results.part()
            os.close(fd)
            results.folder("set")
            self.write(results, sub="x")
            raise KeyboardInterrupt
        self.assertEqual(self.listing(), ["photo.jpg"])

    def test_what_the_user_put_in_the_place_of_a_result_stays(self):
        # Catches a discard that goes by the path alone.
        theirs = self.out / "theirs"
        theirs.mkdir()
        for name in ("new.jpg", "photo.jpg", "part"):
            (theirs / name).write_bytes(b"theirs")
        with self.assertRaises(Cancelled), Results(str(self.out), self.call) as results:
            os.replace(theirs / "new.jpg", self.write(results))
            part, fd = results.part()
            os.close(fd)
            os.replace(theirs / "part", part)
            results.folder("set")
            self.write(results, sub="x")
            self.write(results, sub="y")
            (self.out / "set" / "x").rename(self.out / "moved")
            os.symlink(theirs, self.out / "set" / "x")
            os.unlink(self.out / "set" / "y" / "photo.jpg")
            (self.out / "set" / "y").rename(self.out / "moved-y")
            (self.out / "set" / "y").mkdir()
            raise Cancelled()
        self.assertEqual(self.listing(), sorted([os.path.basename(part), "moved", "moved-y", "moved/photo.jpg", "photo.jpg",
                                                 "set", "set/x", "set/y", "theirs", "theirs/photo.jpg"]))
        self.assertEqual((self.out / "photo.jpg").read_bytes(), b"theirs")

    def test_nothing_appears_after_a_cancel(self):
        with self.assertRaises(Cancelled), Results(str(self.out), self.call) as results:
            part, fd = results.part()
            os.close(fd)
            self.call.stop()
            for step in (results.part, lambda: results.folder("set"),
                         lambda: results.publish(part, "", "a", "jpg")):
                with self.assertRaises(Cancelled):
                    step()
            self.assertEqual(self.listing(), [os.path.basename(part)])
            raise Cancelled()
        self.assertEqual(self.listing(), [])

    def test_long_names_are_cut_to_255_bytes_on_a_character(self):
        with Results(str(self.out), self.call) as results:
            names = [os.path.basename(self.write(results, stem="é" * 200, ext="jpeg")) for _ in range(2)]
            results.folder("ü" * 200)
        self.assertEqual(names, ["é" * 125 + ".jpeg", "é" * 124 + "-2.jpeg"])
        self.assertIn("ü" * 127, self.listing())


if __name__ == "__main__":
    unittest.main()
