"""Which files of a folder are read, and one file turned into passages."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from files import load, walk
from files.skip import Skip
from plugkit.cancel import Call, Cancelled, Failure
from text import show
from text.passages import Passage


class Folder(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp(prefix="dock-find-")).resolve()
        self.addCleanup(__import__("shutil").rmtree, base)
        self.root, self.work, self.outside = base / "in", base / "work", base / "outside"
        for folder in (self.root, self.work, self.outside):
            folder.mkdir()

    def put(self, name, content="beta ships", root=None):
        path = (root or self.root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode() if isinstance(content, str) else content)
        return path

    def sparse(self, name, size):
        with open(self.put(name, ""), "wb") as fh:
            fh.truncate(size)

    def find(self, only=None, max_files=100, max_bytes=1000, check=lambda: None):
        return walk.find(str(self.root), only, str(self.work), max_files, max_bytes, check)


class WalkTest(Folder):
    def test_supported_files_of_all_subfolders_are_listed_in_order_and_others_counted(self):  # AC6
        for name in ("d/e/f.vtt", "a.txt", "sub/B.MD", "c.srt", "photo.png", "noext"):
            self.put(name)
        files, skipped, others = self.find()
        self.assertEqual([f.shown for f in files], ["a.txt", "c.srt", "d/e/f.vtt", "sub/B.MD"])
        self.assertEqual((files[0].path, files[0].size, skipped, others), (str(self.root / "a.txt"), 10, [], 2))

    def test_hidden_files_folders_and_links_are_ignored(self):  # AC8
        self.put(".hidden.md")
        self.put(".git/x.md")
        self.put("secret.md", root=self.outside)
        os.symlink(self.outside / "secret.md", self.root / "link.md")
        os.symlink(self.outside, self.root / "linked")
        self.assertEqual(self.find(), ([], [], 0))

    def test_only_limits_the_run_to_a_folder_or_a_file_of_the_in_or_work_folder(self):  # AC7
        self.put("top.md")
        self.put("sub/one.md")
        self.put("sub/two.md")
        flow = self.put("step/out.md", root=self.work)
        for only, shown in (("sub", ["sub/one.md", "sub/two.md"]), ("sub/two.md", ["sub/two.md"]),
                            (str(self.root / "top.md"), ["top.md"]), (str(flow), ["step/out.md"])):
            with self.subTest(only=only):
                self.assertEqual([f.shown for f in self.find(only)[0]], shown)

    def test_only_outside_missing_hidden_or_of_another_type_fails(self):  # AC7
        self.put("photo.png")
        self.put("x.md", root=self.outside)
        self.put(".git/x.md")
        for only, why in (("../outside/x.md", "inside"), (str(self.outside), "inside"), ("gone.md", "no such"),
                          ("photo.png", "reads"), (".git/x.md", "hidden"), ("a\0b", "NUL")):
            with self.subTest(only=only), self.assertRaisesRegex(Failure, why):
                self.find(only)

    def test_too_many_files_or_bytes_fail_naming_the_limit(self):  # AC10
        for i in range(3):
            self.put(f"{i}.md")
        with self.assertRaisesRegex(Failure, "more than 2 files.*DOCK_FIND_MAX_FILES.*--path"):
            self.find(max_files=2)
        self.assertEqual(len(self.find(max_files=3)[0]), 3)
        for i in range(5):
            self.sparse(f"big{i}.txt", 20_000_000)
        os.remove(self.root / "0.md")
        os.remove(self.root / "1.md")
        os.remove(self.root / "2.md")
        self.assertEqual(len(self.find(max_bytes=20_000_000)[0]), 5)  # exactly 100 MB
        self.sparse("one.txt", 1)
        with self.assertRaisesRegex(Failure, "100 MB.*--path"):
            self.find(max_bytes=20_000_000)

    def test_a_file_over_the_size_limit_is_skipped_and_not_counted_in_the_total(self):  # AC10
        self.sparse("huge.txt", 200_000_000)
        self.put("ok.md")
        files, skipped, _ = self.find()
        self.assertEqual([f.shown for f in files], ["ok.md"])
        self.assertEqual(skipped, [("huge.txt", "too large")])

    def test_a_cancel_check_stops_the_walk(self):
        self.put("a.md")

        def check():
            raise Cancelled

        with self.assertRaises(Cancelled):
            self.find(check=check)


class LoadTest(Folder):
    def load(self, name, content):
        path = self.put(name, content)
        return load.load(walk.Found(str(path), name, path.stat().st_size), Call())

    def test_a_reader_that_breaks_down_skips_the_file_and_quotes_nothing(self):  # R9
        for error in (ValueError("SECRET"), RecursionError("SECRET"), MemoryError("SECRET")):
            with self.subTest(error=type(error).__name__), mock.patch.dict(
                    load.READERS, {".txt": mock.Mock(side_effect=error)}):
                with self.assertRaises(Skip) as caught:
                    self.load("a.txt", "beta")
                self.assertNotIn("SECRET", str(caught.exception))

    def test_a_file_of_too_many_passages_is_skipped(self):
        with mock.patch.object(load, "MAX_PASSAGES", 3):
            self.assertEqual(len(self.load("a.md", "# h\n" * 3)), 3)
            with self.assertRaisesRegex(Skip, "has too much text"):
                self.load("b.md", "# h\n" * 4)

    def test_a_cancel_stops_the_reading_of_one_large_file(self):  # AC20
        path = self.put("a.md", "# h\n" * 20_000)
        call, produced, real = Call(), [], load.READERS[".md"]

        def reading(shown, text):
            for passage in real(shown, text):
                produced.append(passage)
                call.stop()  # the cancel arrives while this file is being read
                yield passage

        with mock.patch.dict(load.READERS, {".md": reading}), self.assertRaises(Cancelled):
            load.load(walk.Found(str(path), "a.md", path.stat().st_size), call)
        self.assertLessEqual(len(produced), 1001)

    def test_only_refuses_a_link_below_the_folder_but_not_one_above_it(self):  # AC8
        self.put("sub/a.md")
        os.symlink(self.root / "sub", self.root / "linked")
        os.symlink(self.root / "sub" / "a.md", self.root / "sub" / "b.md")
        for only in ("linked", "linked/a.md", "sub/b.md", str(self.root / "linked")):
            with self.subTest(only), self.assertRaisesRegex(Failure, "symbolic link"):
                self.find(only)
        alias = self.root.parent / "alias"
        os.symlink(self.root, alias)  # as /tmp is on macOS
        for only in (str(alias / "sub"), str(alias / "sub" / "a.md")):
            with self.subTest(only):
                self.assertEqual([f.shown for f in self.find(only)[0]], ["sub/a.md"])
        self.assertEqual(walk.find(str(alias), "sub", None, 9, 99, lambda: None)[0][0].shown, "sub/a.md")

    def test_a_folder_swapped_for_a_link_before_it_is_opened_is_not_followed(self):  # AC8
        self.put("sub/a.md")
        self.put("secret.md", root=self.outside)

        def check():  # runs between the listing of the root and that of sub
            if not (self.root / "sub").is_symlink():
                (self.root / "sub").rename(self.root.parent / "gone")
                os.symlink(self.outside, self.root / "sub")

        self.assertEqual(self.find(check=check)[:2], ([], [("sub", "cannot be read")]))

    def test_each_text_type_gives_passages_with_its_own_place(self):  # AC11
        srt = "1\n00:12:41,000 --> 00:12:44,000\nbeta ships\n"
        for name, content, place in (("a.TXT", "\n\nbeta ships\n", "line 3"), ("b.md", "# Plan\nbeta ships", '"Plan"'),
                                     ("c.srt", srt, "00:12:41"),
                                     ("d.vtt", "WEBVTT\n\n" + srt.replace(",", "."), "00:12:41")):
            with self.subTest(name):
                self.assertEqual(self.load(name, content), [Passage(name, place, "beta ships")])

    def test_an_unusable_file_is_skipped_with_its_reason(self):  # AC9, AC15
        for name, content, why in (("a.txt", b"caf\xe9", "not UTF-8 text"), ("b.txt", "--- ...", "no text"),
                                   ("c.md", show.MARKER + "\n\nbeta ships\n", "saved by find")):
            with self.subTest(name), self.assertRaisesRegex(Skip, why):
                self.load(name, content)

    def test_a_file_swapped_for_a_link_or_a_pipe_or_grown_is_not_read(self):
        secret = self.put("secret.txt", root=self.outside)
        os.symlink(secret, self.root / "link.txt")
        os.mkfifo(self.root / "pipe.txt")
        self.put("grown.txt", "beta ships and more")
        for name, why in (("link.txt", "cannot be read"), ("pipe.txt", "cannot be read"), ("grown.txt", "changed")):
            with self.subTest(name), self.assertRaisesRegex(Skip, why):
                load.load(walk.Found(str(self.root / name), name, 10), Call())

    def test_a_pdf_or_word_file_that_grew_since_the_listing_is_not_read(self):  # AC10
        for name in ("a.pdf", "b.docx"):
            path = self.put(name, "more than the four bytes listed")
            with self.subTest(name), self.assertRaisesRegex(Skip, "changed"):
                load.load(walk.Found(str(path), name, 4), Call())

    def test_a_file_name_that_is_not_utf8_is_skipped(self):
        class Entry:  # macOS refuses to create such a name, Linux does not
            name, path = "bad\udcff.txt", str(self.root / "bad\udcff.txt")

            def is_symlink(self):
                return False

            def is_dir(self, follow_symlinks=True):
                return False

            def is_file(self, follow_symlinks=True):
                return True

        class Scan(list):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with mock.patch("os.scandir", lambda path: Scan([Entry()])):
            self.assertEqual(self.find()[:2], ([], [("bad?.txt", "name is not UTF-8")]))


if __name__ == "__main__":
    unittest.main()
