"""How much disk space a folder uses."""

import os

import pytest

import sizes
from rig import disk, fill


def measure(path, seen=None, stop=lambda: False, progress=lambda size: None):
    return sizes.measure(path, set() if seen is None else seen, stop, progress)


def test_a_file_with_two_hard_links_counts_once_in_a_scan(home):
    a, b = fill(home / "a", 50_000, 10), fill(home / "b", 9_000)
    os.link(a / "f0", a / "again")
    os.link(a / "f0", b / "again")
    seen, steps = set(), []
    assert measure(a, seen, progress=steps.append).bytes == disk(a, a / "f0", a / "f1")
    assert measure(b, seen).bytes == disk(b, b / "f0")
    assert sum(steps) == disk(a, a / "f0", a / "f1")


def test_a_link_is_not_followed(home):
    outside = fill(home / "outside", 500_000)
    folder = fill(home / "cache", 10)
    (folder / "folder").symlink_to(outside)
    (folder / "file").symlink_to(outside / "f0")
    assert measure(folder).bytes == disk(folder, folder / "f0", folder / "folder", folder / "file")


def test_an_unreadable_folder_is_reported_and_the_rest_counted(home):
    folder = fill(home / "cache", 9_000)
    locked = fill(folder / "locked", 9_000)
    locked.chmod(0)
    try:
        found = measure(folder)
        size = disk(folder, folder / "f0", locked)
    finally:
        locked.chmod(0o700)
    assert found.bytes == size
    assert found.unreadable == [(str(locked), "cannot be read: permission denied")]


def test_measuring_stops_when_told_to(home):
    folder = fill(home / "cache", *[10] * 20)
    steps = []
    with pytest.raises(sizes.Stopped):
        measure(folder, stop=lambda: len(steps) >= 3, progress=steps.append)
    assert len(steps) == 3


def test_a_folder_on_another_disk_is_reported_and_not_counted(home, monkeypatch):
    folder = fill(home / "cache", 9_000)
    here = os.lstat(folder)
    monkeypatch.setattr(os, "lstat", lambda path: os.stat_result([*here[:2], here.st_dev + 1, *here[3:]],
                                                                  {"st_blocks": here.st_blocks}))
    found = measure(folder)  # as if the folder were on this disk and its file on another
    monkeypatch.undo()
    assert (found.bytes, found.mounts) == (here.st_blocks * 512, [str(folder / "f0")])
