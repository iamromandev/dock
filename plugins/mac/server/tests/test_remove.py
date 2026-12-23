"""Moving to the Trash and deleting, with a fake `trash`."""

import errno
import fcntl
import os

import remove
from rig import fill, script, tree


def identity(path):
    info = path.lstat()
    return info.st_dev, info.st_ino


def test_trash_moves_the_folder(home, tools):
    path = fill(home / "cache", 10)
    assert remove.trash(path, tools.trash) is None
    assert not path.exists()
    assert (tools.trashed / "cache/f0").exists()


def test_a_failure_of_trash_is_told(home, tmp_path):
    path = fill(home / "cache", 10)
    real = ('echo \'2026-12-23 trash[1:2] # Error attempting to move /x to the trash folder, Error Domain=NSCocoaError'
            'Domain Code=4 "The file “x” doesn’t exist." UserInfo={NSURL=file:///x}\' >&2; exit 5')
    assert remove.trash(path, script(tmp_path / "a", real)) == "The file “x” doesn’t exist."
    assert remove.trash(path, script(tmp_path / "b", "exit 5")) == "trash failed with exit code 5"
    assert "trash could not be started" in (remove.trash(path, str(tmp_path / "none")) or "")
    assert path.exists()


def test_delete_removes_a_read_only_tree_and_follows_no_link(home):
    outside = fill(home / "outside", 10)
    path = fill(home / "cache", 10)
    inner = fill(path / "a/b", 10)
    (inner / "link").symlink_to(outside)
    for folder in (inner, inner.parent, path):
        folder.chmod(0o555)  # as Go leaves its module cache
    before = tree(outside)
    assert remove.delete(path, identity(path)) is None
    assert not path.exists()
    assert tree(outside) == before


def test_delete_changes_no_folder_outside_the_item_and_tells_the_failure(home):
    path = fill(home / "parent/cache", 10)
    path.parent.chmod(0o555)
    try:
        reason = remove.delete(path, identity(path))
        mode = path.parent.stat().st_mode & 0o777
    finally:
        path.parent.chmod(0o755)
    assert reason == "Permission denied (cache); a part of it may be gone"
    assert mode == 0o555
    assert path.exists()


def test_delete_removes_a_single_file(home):
    fill(home / "logs", 10, 10)
    assert remove.delete(home / "logs/f0", identity(home / "logs/f0")) is None
    assert [p.name for p in (home / "logs").iterdir()] == ["f1"]


def test_delete_enters_no_folder_of_another_disk(home, monkeypatch):
    path = fill(home / "cache")
    inner = fill(path / "disk", 10)
    info, number, real = identity(path), inner.stat().st_ino, os.fstat

    def fstat(fd):
        found = real(fd)
        if found.st_ino != number:
            return found
        return os.stat_result([*found[:2], found.st_dev + 1, *found[3:]])

    monkeypatch.setattr(os, "fstat", fstat)
    reason = remove.delete(path, info)
    monkeypatch.undo()
    assert reason == "another disk is mounted there (cache/disk); a part of it may be gone"
    assert (inner / "f0").exists()


def test_delete_leaves_what_replaced_the_item_alone(home):
    """The swap that can still happen between the check and the removal."""
    path = fill(home / "a/cache", 10)
    info = identity(path)
    path.rename(home / "old")
    fill(path, 10)
    assert remove.delete(path, info) == "changed since the scan"
    path.parent.rename(home / "b")
    path.parent.symlink_to(home / "b")
    assert remove.delete(path, identity(home / "b/cache")) is not None
    assert (home / "b/cache/f0").exists()


def test_delete_stops_when_a_folder_is_moved_out_of_the_item(home, monkeypatch):
    """As an updater does that unpacks a new version in its cache and then moves it to its place."""
    real = os.listdir
    # What the folder "sub" holds, and the folder that is being read when "sub" is moved out.
    for number, (inside, mode, reading) in enumerate((("f", 0o755, "."), ("inner", 0o755, "inner"), ("inner", 0o555, "."))):
        path = home / f"cache{number}"
        moved = path / "sub"
        kept = home / f"kept{number}"
        moved.mkdir(parents=True)
        (moved / inside).touch() if inside == "f" else (moved / inside).mkdir(mode)
        watched = (moved / reading).stat().st_ino

        def listdir(fd, moved=moved, kept=kept, watched=watched):
            names = real(fd)
            if os.fstat(fd).st_ino == watched:
                moved.rename(kept)
            return names

        with monkeypatch.context() as m:
            m.setattr(os, "listdir", listdir)
            reason = remove.delete(path, identity(path))
        assert reason and reason.startswith("moved away while it was being deleted (cache"), number
        assert (kept / inside).stat().st_mode & 0o777 == (0o644 if inside == "f" else mode), number


def test_delete_stops_when_it_cannot_be_sure_of_a_folder(home, monkeypatch):
    path, other = fill(home / "cache/sub", 10).parent, fill(home / "other", 10)
    real = os.open

    def swap(name, *args, **options):  # between the look at the folder and its opening
        if name == "sub":
            (path / "sub").rename(home / "old")
            other.rename(path / "sub")
        return real(name, *args, **options)

    def move(name, *args, **options):  # right after its opening
        fd = real(name, *args, **options)
        if name == "inner":
            (locked / "sub").rename(home / "moved")
        return fd

    where, asked = fcntl.fcntl, []

    def no_path(*args):  # after the first folder was entered
        asked.append(args)
        if len(asked) > 3:
            raise OSError(errno.ENOSPC, "No space left on device")
        return where(*args)

    with monkeypatch.context() as m:
        m.setattr(fcntl, "fcntl", no_path)
        assert "its place on the disk cannot be read (cache" in (remove.delete(path, identity(path)) or "")
        assert (path / "sub/f0").exists()
    locked = home / "locked"
    fill(locked / "sub/inner").chmod(0o555)
    with monkeypatch.context() as m:
        m.setattr(os, "open", move)
        assert "moved away" in (remove.delete(locked, identity(locked)) or "")
    assert (home / "moved/inner").stat().st_mode & 0o777 == 0o555  # not made writable any more
    with monkeypatch.context() as m:
        m.setattr(os, "open", swap)
        assert remove.delete(path, identity(path)) == "changed while it was being deleted (cache/sub); a part of it may be gone"
    assert (path / "sub/f0").exists()
