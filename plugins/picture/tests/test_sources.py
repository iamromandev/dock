"""Which images the named files and folders stand for."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from files.sources import MAX_BYTES, find
from plugkit.cancel import Cancelled, Failure


class Sources(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp(prefix="dock-picture-")).resolve()
        self.addCleanup(shutil.rmtree, base)
        self.root, self.work, self.outside = base / "Downloads", base / "work", base / "outside"
        for folder in (self.root, self.work, self.outside):
            folder.mkdir()

    def put(self, name, content=b"x", root=None):
        path = (root or self.root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def sparse(self, name, size):
        with open(self.put(name), "r+b") as fh:
            fh.truncate(size)

    def find(self, *names, subfolders=False, most=100, in_dir=True, work=None, check=lambda: None):
        return find(names, str(self.root) if in_dir else None, work and str(work), subfolders, most, check)

    def tree(self):
        for name in ("b.JPG", "a.heic", "notes.txt", ".hidden.png", "sub/c.png", "sub/deep/d.webp", ".dir/e.png"):
            self.put(name)
        self.put("secret.png", root=self.outside)
        os.symlink(self.outside / "secret.png", self.root / "link.png")
        os.symlink(self.outside, self.root / "linked")

    def test_a_folder_gives_its_own_images_and_counts_other_files(self):
        self.tree()
        sources, folder, others, skipped = self.find(".", subfolders=False)
        self.assertEqual([(s.shown, s.stem, s.folder, s.size) for s in sources],
                         [("a.heic", "a", "", 1), ("b.JPG", "b", "", 1)])
        self.assertEqual([s.path for s in sources], [str(self.root / "a.heic"), str(self.root / "b.JPG")])
        self.assertEqual((folder, others, skipped), ("Downloads", 1, []))

    def test_subfolders_are_added_with_their_place(self):
        self.tree()
        sources = self.find(".", subfolders=True)[0]
        self.assertEqual([(s.shown, s.folder) for s in sources],
                         [("a.heic", ""), ("b.JPG", ""), ("sub/c.png", "sub"), ("sub/deep/d.webp", "sub/deep")])

    def test_more_images_than_the_limit_fails_and_names_the_setting(self):
        for n in range(4):
            self.put(f"d/{n}.png")
        for names in (["d"], [f"d/{n}.png" for n in range(4)]):
            with self.subTest(names=names):
                with self.assertRaises(Failure) as caught:
                    self.find(*names, most=3)
                self.assertIn("DOCK_PICTURE_MAX_FILES", str(caught.exception))
        self.assertEqual(len(self.find("d", "d/0.png", most=4)[0]), 4)

    def test_the_same_image_named_twice_is_used_once(self):
        self.put("d/a.png")
        os.symlink(self.root / "d" / "a.png", self.root / "alias.png")
        sources, folder, _, _ = self.find("d/a.png", "./d/a.png", "alias.png", "d")
        self.assertEqual([s.shown for s in sources], ["d/a.png"])
        self.assertIsNone(folder)  # more than one name
        os.link(self.root / "d" / "a.png", self.root / "d" / "b.png")  # a file of its own to the user
        self.assertEqual([s.shown for s in self.find("d/a.png", "d")[0]], ["d/a.png", "d/b.png"])
        if (self.root / "d" / "A.PNG").exists():  # a disk that ignores case
            for names, shown in ((("d/a.png", "d/A.PNG"), ["d/a.png"]), (("d/A.PNG", "d"), ["d/A.PNG", "d/b.png"]),
                                 (("d", "d/A.PNG"), ["d/a.png", "d/b.png"])):
                with self.subTest(names=names):
                    self.assertEqual([s.shown for s in self.find(*names)[0]], shown)

    def test_folders_that_overlap_are_visited_once(self):
        self.tree()
        locked = self.root / "sub" / "locked"
        locked.mkdir(mode=0)
        self.addCleanup(locked.chmod, 0o700)
        self.put("sub/words.txt")
        for names, shown in (((".", "sub"), ["a.heic", "b.JPG", "sub/c.png", "sub/deep/d.webp"]),
                             (("sub", "."), ["sub/c.png", "sub/deep/d.webp", "a.heic", "b.JPG"])):
            with self.subTest(names=names):
                sources, _, others, skipped = self.find(*names, subfolders=True)
                self.assertEqual([s.shown for s in sources], shown)
                self.assertEqual((others, skipped), (2, [("sub/locked", "folder cannot be read")]))

    def test_bad_names_among_several_are_listed_with_a_reason(self):
        self.put("good")  # no extension: read by content, since it is named
        self.sparse("big.png", MAX_BYTES + 1)
        os.mkfifo(self.root / "pipe.png")
        sources, _, _, skipped = self.find("good", "big.png", "no\nsuch.png", "pipe.png")
        self.assertEqual([(s.shown, s.stem) for s in sources], [("good", "good")])
        self.assertEqual(skipped, [("big.png", "over 100 MB"), ("no such.png", "no such file"),
                                   ("pipe.png", "not a file")])

        # a Mac's disk takes no names that are not UTF-8, so the test only says that these are
        for name in ("d/odd.png", "d/odd.txt", "d/odd/a.png"):
            self.put(name)
        with mock.patch("files.sources._utf8", lambda name: "odd" not in name):
            self.assertEqual(self.find("d")[2:], (1, [("odd.png", "name is not UTF-8")]))
            self.assertEqual(self.find("d", subfolders=True)[2:], (1, [("odd", "folder name is not UTF-8"),
                                                                       ("odd.png", "name is not UTF-8")]))

    def test_one_bad_name_alone_fails_with_its_reason(self):
        self.sparse("big.png", MAX_BYTES + 1)
        for name, reason in [("big.png", "100 MB"), ("gone.png", "no such file")]:
            with self.subTest(name):
                with self.assertRaises(Failure) as caught:
                    self.find(name)
                self.assertIn(name, str(caught.exception))
                self.assertIn(reason, str(caught.exception))

    def test_nothing_outside_the_in_folder_is_read(self):
        self.put("a.png")
        self.put("secret.png", root=self.outside)
        os.symlink(self.outside, self.root / "out-link")
        for name in (str(self.outside), "../outside/secret.png", "out-link", "out-link/secret.png"):
            with self.subTest(name):
                with self.assertRaises(Failure) as caught:
                    self.find("a.png", name)
                self.assertIn("inside the in folder", str(caught.exception))

    def test_without_an_in_folder_the_work_folder_of_a_flow_is_used(self):
        self.put("step.png", root=self.work)
        sources = self.find("step.png", in_dir=False, work=self.work)[0]
        self.assertEqual([s.path for s in sources], [str(self.work / "step.png")])
        with self.assertRaises(Failure):
            self.find("step.png", in_dir=False)
        # a flow passes absolute paths: only the file name is shown
        absolute = self.find(str(self.work / "step.png"), work=self.work)[0]
        self.assertEqual([s.shown for s in absolute], ["step.png"])

    def test_a_cancel_stops_the_walk(self):
        self.put("a.png")

        def check():
            raise Cancelled()

        with self.assertRaises(Cancelled):
            self.find(".", check=check)


if __name__ == "__main__":
    unittest.main()
