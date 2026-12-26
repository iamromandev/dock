"""Which images the named files and folders stand for. The walk itself is describe's, and tested there."""

import os

from files.sources import find


def put(root, *names):
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")


def found(root, *names):
    return find(list(names), str(root), None, False, 100, lambda: None)


# Catches a format that is left out, and a hidden file, a link or a subfolder that is taken along.
def test_a_folder_gives_the_images_of_all_six_formats(tmp_path):  # AC3
    six = ["a.heic", "b.JPG", "c.png", "d.webp", "e.tiff", "f.avif"]
    put(tmp_path, *six, "sub/g.png", ".hidden.png", "notes.txt")
    os.symlink(tmp_path / "c.png", tmp_path / "link.png")
    sources, _, others, skipped = found(tmp_path, ".")
    assert [one.shown for one in sources] == six
    assert (others, skipped) == (1, [])


# Catches a result that follows the order of the names, and a file counted twice (R9).
def test_the_order_of_the_names_changes_nothing(tmp_path):
    put(tmp_path, "d/a.png", "b.png")
    os.symlink(tmp_path / "d" / "a.png", tmp_path / "alias.png")
    names = ["gone.png", "b.png", "alias.png", "d", "d/a.png", "also-gone.png"]
    sources, _, _, skipped = first = found(tmp_path, *names)
    assert found(tmp_path, *reversed(names)) == first
    assert len(sources) == 2 and len(skipped) == 2


# Catches two photos that the page can't tell apart: a flow names folders and files by their absolute paths.
def test_absolute_names_say_which_folder_an_image_is_in(tmp_path):
    put(tmp_path, "p/DCIM/a.png", "q/DCIM/a.png", "r/b.png", "s/b.png")
    sources = found(tmp_path, *(str(tmp_path / name) for name in ("p/DCIM", "q/DCIM", "r/b.png", "s/b.png")))[0]
    assert [one.shown for one in sources] == ["p/DCIM/a.png", "q/DCIM/a.png", "r/b.png", "s/b.png"]
    assert [one.shown for one in found(tmp_path, str(tmp_path / "p/DCIM"))[0]] == ["a.png"]
