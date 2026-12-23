"""The check just before a removal: each case changes one thing after the scan."""

import dataclasses
import os
from pathlib import Path

import pytest

import guard
import scans
from inuse import Usage
from rig import Clock, fill

FREE = Usage(frozenset(), frozenset(), "on / (")
XCODE = "Library/Developer/Xcode/DerivedData"


@pytest.fixture
def found(home):
    """Scans the only cache in the home, at this path, and gives its item."""
    def found(path):
        fill(home / path, 10)
        s = scans.Scans(home, Clock(), ("darwin", "15.0"), lambda apps: FREE, os.getuid())
        scan_id = s.start(["dev", "brew", "xcode"])
        s.join(30)
        return s.take(s.poll(scan_id)["items"][0]["id"])
    return found


def check(item, home, usage=FREE, uid=None):
    return guard.check(item, home, os.getuid() if uid is None else uid, lambda apps: usage)


def replaced(home, path):
    path.rename(home / "old")
    fill(path, 10)


def a_file_now(home, path):
    path.rename(home / "old")
    path.write_text("x")


def a_link(home, path):
    path.rename(home / "old")
    path.symlink_to(home / "old")  # even to the very folder that was scanned


def under_a_link(home, path):
    path.parent.rename(home / "old")
    path.parent.symlink_to(home / "old")


def far_under_a_link(home, path):
    path.parent.parent.rename(home / "old")
    path.parent.parent.symlink_to(home / "old")


def gone(home, path):
    path.rename(home / "old")


@pytest.mark.parametrize(("change", "reason"), [
    (None, None),
    (replaced, "changed since the scan"),
    (a_file_now, "changed since the scan"),
    (a_link, "reached through a symbolic link"),
    (under_a_link, "reached through a symbolic link"),
    (far_under_a_link, "reached through a symbolic link"),
    (gone, "no longer there"),
])
def test_only_the_folder_that_was_scanned_passes(home, found, change, reason):
    item = found(XCODE)
    if change:
        change(home, item.path)
    assert check(item, home) == reason


def test_an_item_that_came_into_use_is_left_alone(home, found):
    item = found(XCODE)
    not_asked = Usage(frozenset(), None, "")
    assert guard.check(item, home, os.getuid(), lambda apps: FREE if apps else not_asked) is None
    opened = Usage(frozenset({("clang", str(item.path / "f0").casefold())}), frozenset(), "")
    assert check(item, home, opened) == "in use by clang"
    assert check(item, home, Usage(frozenset(), frozenset({"com.apple.dt.Xcode"}), "")) == "in use by com.apple.dt.Xcode"
    assert check(item, home, Usage(None, frozenset(), "")) == "cannot check what is in use"


def test_a_folder_that_is_not_a_known_place_or_not_the_users_is_refused(home, found):
    item = found(".cache/uv")
    info = fill(home / "Documents", 10).lstat()
    other = dataclasses.replace(item, path=home / "Documents", inode=info.st_ino)
    assert check(other, home) == "not a place that can be cleaned"
    assert check(dataclasses.replace(item, device=item.device + 1), home) == "changed since the scan"
    assert check(item, home, uid=os.getuid() + 1) == "belongs to another user"


def test_an_item_with_a_disk_mounted_in_it_since_the_scan_is_left_alone(home, found):
    item = found(".cache/uv")
    mounted = Usage(frozenset(), frozenset(), f"/dev/disk9 on {item.path}/a (apfs)".casefold())
    assert check(item, home, mounted) == "another disk is mounted inside it"
    assert check(item, home, Usage(frozenset(), frozenset(), None)) == "cannot check which disks are mounted"


def test_the_look_at_the_disk_comes_after_the_slow_check(home, found):
    item = found(".cache/uv")

    def swap(apps):
        a_link(home, item.path)
        return FREE

    assert guard.check(item, home, os.getuid(), swap) == "reached through a symbolic link"


def test_a_path_that_is_not_below_the_home_is_never_looked_at(home):
    outside = fill(home.parent / "outside", 10)
    for path in (outside, home / "../outside", home, Path("/")):
        with pytest.raises(guard.Unsafe, match="not inside the home folder"):
            guard.look(home, path, os.getuid())
