"""Large and old files: which folders may be searched, what is found there and what is left alone."""

import contextlib
import errno
import os
import stat
import subprocess
import time
import unicodedata
from types import SimpleNamespace

import pytest

import guard
import large
import scans
from inuse import Usage
from rig import disk, fill, scan

FREE = Usage(frozenset(), None, "")
YEARS = 2 * 365 * 86400


def find(home, *folders, min_mb=100, days=365, usage=FREE, **options):
    return scan(home, usage, lambda s: s.start_large([str(f) for f in folders], min_mb, days), **options)


def old(path, age=YEARS):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * 1000)
    when = time.time() - age
    os.utime(path, (when, when))
    return path


def names(found):
    return sorted(i["name"] for i in found["items"])


def test_files_that_are_large_or_old_are_listed_and_none_is_selected(home):
    movies = fill(home / "Movies", 1_000_000)
    with (movies / "big").open("wb") as f:
        f.truncate(150_000_000)  # takes no space on disk
    first = old(movies / "deep/old")
    opened, changed = old(movies / "opened"), old(movies / "changed")
    os.utime(opened, (time.time(), time.time() - YEARS))
    os.utime(changed, (time.time() - YEARS, time.time()))
    found, items = find(home, movies, movies / "deep")  # a folder in another one is searched once
    assert names(found) == ["big", "old"]
    assert found["items"][0] == {"id": found["items"][0]["id"], "category": "large", "name": "old", "path": str(first),
                                 "size": disk(first), "state": "not selected", "reason": None}
    assert (found["skipped"], found["more"]) == ([], 0)
    assert [guard.check(i, home, os.getuid(), lambda with_apps: FREE) for i in items] == [None, None]


def test_the_200_largest_are_shown_and_the_rest_counted(home):
    for n in range(201):
        old(home / f"Movies/{n}")
    (home / "Movies/7").write_bytes(b"x" * 50_000)
    os.utime(home / "Movies/7", (0, 0))
    found, _ = find(home, home / "Movies")
    assert (len(found["items"]), found["more"], found["items"][0]["name"]) == (200, 1, "7")


def test_a_folder_that_must_not_be_searched_is_refused_before_a_scan(home):
    movies, dock = fill(home / "Movies"), fill(home / "work/dock")
    for folder in ("Library/x", ".ssh/keys", ".Trash", "Movies/.hidden/x", "Pictures/My.photoslibrary/originals"):
        fill(home / folder)
    (home / "file").write_text("x")
    outside = fill(home.parent / "outside")
    (home / "out").symlink_to(outside)
    (movies / "lib").symlink_to(home / "Library")
    os.chflags(fill(home / "flagged/x").parent, stat.UF_HIDDEN)
    s = scans.Scans(home, lambda: 0.0, ("darwin", "15.0"), lambda with_apps: FREE, os.getuid(), dock_folders=[dock])
    refused = [
        "", ".", f"{home}/", "Library", "Library/x", "library/X", "LIBRARY/", ".ssh", ".SSH/keys", ".trash", ".Trash/",
        "Movies/../Library", "Movies/lib/x", "Movies/.hidden", "Movies/.hidden/x", "work/dock", "flagged", "flagged/x", "Work/DOCK/", "out",
        "Pictures/My.photoslibrary", "Pictures/my.PhotosLibrary/originals", "file", "missing", "..", "/tmp", "/",
        str(outside), "/Users", "a\0b", "\ud800",
    ]
    for folder in refused:
        path = folder if folder.startswith("/") else f"{home}/{folder}"
        with pytest.raises(scans.Refusal) as e:
            s.start_large([str(movies), path], 100, 365)
        assert e.value.status == 400, path
    with pytest.raises(scans.Refusal, match="full path"):
        s.start_large(["Movies"], 100, 365)
    assert s.start_large([str(movies)], 100, 365)  # none of them started a scan, or this one would be refused


def test_a_folder_named_in_another_way_is_searched_under_its_real_name(home):
    real = old(home / "Vidéos/old")
    (home / "link").symlink_to(real.parent)
    for text in ("vidéos/", unicodedata.normalize("NFD", "Vidéos"), "Vidéos/../Vidéos", "link"):
        found, items = find(home, f"{home}/{text}")
        assert [unicodedata.normalize("NFC", i["path"]) for i in found["items"]] == [str(real)], text
        assert guard.check(items[0], home, os.getuid(), lambda with_apps: FREE) is None


def test_hidden_folders_packages_links_and_dock_are_not_entered(home):
    work = home / "work"
    outside = old(home / "outside/old")
    for folder in (".git", "My.photoslibrary/a", "Tool.APP", "dock", "bundle/Contents", "plain", "locked"):
        old(work / folder / f"in-{folder[:4]}")
    (work / "bundle/Contents/Info.plist").write_text("")
    for folder in ("Novel.scriv", "photos.VideosLibrary/a", "marked", "flagged"):
        old(work / folder / "in-more")
    bundle_bit = f"{0x2000 << 176:064x}"  # in the flags at byte 8 of 32
    subprocess.run(["/usr/bin/xattr", "-wx", "com.apple.FinderInfo", bundle_bit, str(work / "marked")], check=True)
    os.chflags(work / "flagged", stat.UF_HIDDEN)
    (work / "link").symlink_to(outside.parent)
    (work / "file-link").symlink_to(outside)
    (work / "locked").chmod(0)
    try:
        found, _ = find(home, work, dock_folders=[work / "dock"])
        nothing, _ = find(home, work / "locked")
    finally:
        (work / "locked").chmod(0o700)
    assert names(found) == ["in-plai"]
    assert found["skipped"] == nothing["skipped"] == [
        {"path": str(work / "locked"), "reason": "cannot be read: permission denied"}]


def test_a_file_that_changed_since_the_scan_or_is_open_is_left_alone(home):
    path = old(home / "Movies/old")
    info = path.stat()
    _, (item,) = find(home, home / "Movies")

    def check(usage=FREE):
        return guard.check(item, home, os.getuid(), lambda with_apps: usage)

    assert check(Usage(frozenset({("vlc", str(path).casefold())}), None, "")) == "in use by vlc"
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 1))
    assert check() == "changed since the scan"
    path.write_bytes(b"longer" * 1000)
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
    assert check() == "changed since the scan"


def test_a_file_with_another_name_elsewhere_says_that_moving_it_frees_nothing(home):
    path = old(home / "Movies/old")
    os.link(path, home / "again")
    found, _ = find(home, home / "Movies")
    assert [(i["state"], i["reason"]) for i in found["items"]] == [
        ("not selected", "the same file has 2 names (hard links), so removing one frees no space")]


def test_what_cannot_be_offered_is_not_entered_or_listed(home, monkeypatch):
    """Other disks, other users, files in the cloud and folders that cannot be looked at, as the system shows them."""
    work = home / "work"
    for name in ("mine", "theirs", "evicted", "disk/a", "cloud/b", "odd/c"):
        old(work / name)
    changes = {"theirs": {"st_uid": os.getuid() + 1}, "evicted": {"st_flags": large.DATALESS},
               "disk": {"st_dev": work.stat().st_dev + 1}, "cloud": {"st_flags": large.DATALESS}}
    scandir, look, finder_flags = os.scandir, os.stat, large._finder_flags

    def changed(name, info):
        fields = {f: getattr(info, f) for f in dir(info) if f.startswith("st_")}
        return SimpleNamespace(**fields | changes.get(name, {}))

    @contextlib.contextmanager
    def fake_scandir(path):
        with scandir(path) as entries:
            yield [SimpleNamespace(name=e.name, path=e.path, stat=lambda e=e, **o: changed(e.name, e.stat(**o)))
                   for e in entries]

    def fake_flags(path):
        if path.name == "odd":
            raise OSError(errno.EIO, "Input/output error")
        return finder_flags(path)

    with pytest.raises(FileNotFoundError):
        finder_flags(work / "missing")  # an error is not "no flags"
    monkeypatch.setattr(large, "_finder_flags", fake_flags)
    monkeypatch.setattr(os, "scandir", fake_scandir)
    found, _ = find(home, work)
    monkeypatch.setattr(os, "scandir", scandir)
    assert names(found) == ["mine"]
    assert {(s["path"], s["reason"]) for s in found["skipped"]} == {
        (str(work / "disk"), "it is on another disk"), (str(work / "cloud"), "it is only in the cloud"),
        (str(work / "odd"), "Input/output error")}
    monkeypatch.setattr(os, "stat", lambda path, **o: (
        changed("cloud", look(path, **o)) if str(path).endswith("/cloud") else look(path, **o)))
    for name, reason in (("cloud", "only in the cloud"), ("odd", "cannot be told from a package")):
        with pytest.raises(scans.Refusal, match=reason):
            find(home, work / name)
