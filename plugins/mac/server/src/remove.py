"""The two ways to remove something. Both trust their caller to have checked the path with guard.check just before.
They return why it failed, or None when it is done."""

import fcntl
import os
import re
import stat
import subprocess
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path


def trash(path: Path, program: str) -> str | None:
    """Moves `path` to the user's Trash with macOS's `trash`, which keeps both items when the name is taken there.
    Only its exit code tells whether that worked: the Trash cannot be listed without Full Disk Access. There is no
    time limit, because stopping it halfway could leave the item in two places."""
    try:
        # -s: exit with an error when a move fails. The path is absolute, so it cannot be read as an option.
        done = subprocess.run([program, "-s", str(path)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.PIPE, check=False)
    except OSError as e:
        return f"trash could not be started: {e.strerror}"
    if done.returncode == 0:
        return None
    text = done.stderr.decode(errors="replace").strip()
    message = re.search(r'Code=-?\d+ "(.*?)" UserInfo', text)
    if message:
        return message[1]
    return text.splitlines()[-1] if text else f"trash failed with exit code {done.returncode}"


class _Stuck(Exception):
    """What could not be deleted, and why."""


def delete(path: Path, identity: tuple[int, int]) -> str | None:
    """Deletes `path` for good if it still is what the check saw (`identity`: its device and inode). Stops at the
    first thing that cannot be deleted. Everything is reached from an open folder, never again by its path, so no
    folder on the way can be swapped for a link, and no folder of another disk is entered. An open folder can still be
    moved away by another program, so its place is asked for before each step."""
    try:
        with _folder(path.parent) as parent:
            info = os.lstat(path.name, dir_fd=parent)
            if (info.st_dev, info.st_ino) != identity:
                return "changed since the scan"
            _Deletion(parent, path.name, info.st_dev).run(path.name, parent, path.name)
    except _Stuck as e:
        return f"{e}; a part of it may be gone"
    except OSError as e:
        return e.strerror or type(e).__name__
    except RecursionError:
        return "its folders are nested too deeply; a part of it may be gone"
    return None


class _Deletion:
    """The removal of the item `name` in the open folder `top`."""

    def __init__(self, top: int, name: str, device: int):
        self.top, self.device = top, device
        self.top_path = _place(top)
        self.item_path = self.top_path.rstrip(b"/") + b"/" + os.fsencode(name)

    def run(self, name: str, parent: int, shown: str):
        """Deletes the file or folder `name` in the open folder `parent`. `shown` names it for the user."""
        try:
            self._still_there(parent, shown)
            seen = os.lstat(name, dir_fd=parent)
            if stat.S_ISDIR(seen.st_mode):
                with _folder(name, parent) as folder:
                    self._empty(folder, seen, shown)
                self._still_there(parent, shown)
                os.rmdir(name, dir_fd=parent)
            else:
                os.unlink(name, dir_fd=parent)
        except FileNotFoundError:
            pass  # its own program was faster
        except OSError as e:
            raise _Stuck(f"{e.strerror or type(e).__name__} ({shown})") from None

    def _empty(self, folder: int, seen: os.stat_result, shown: str):
        info = os.fstat(folder)
        if info.st_dev != self.device:
            raise _Stuck(f"another disk is mounted there ({shown})")
        if (info.st_dev, info.st_ino) != (seen.st_dev, seen.st_ino):
            raise _Stuck(f"changed while it was being deleted ({shown})")
        self._still_there(folder, shown)
        if not info.st_mode & stat.S_IWUSR:  # as Go leaves its module cache; nothing in it could be removed
            os.fchmod(folder, stat.S_IMODE(info.st_mode) | stat.S_IWUSR)
        for entry in os.listdir(folder):
            self.run(entry, folder, f"{shown}/{entry}")

    def _still_there(self, folder: int, shown: str):
        """Raises _Stuck when this open folder is not in the item any more, or the item not in its own place."""
        try:
            place = _place(folder)
        except OSError:
            raise _Stuck(f"its place on the disk cannot be read ({shown})") from None
        if folder == self.top:
            inside = place == self.top_path
        else:
            inside = place == self.item_path or place.startswith(self.item_path + b"/")
        if not inside:
            raise _Stuck(f"moved away while it was being deleted ({shown})")


def _place(folder: int) -> bytes:
    """Where an open folder is now, always written the same way whatever links led to it."""
    return fcntl.fcntl(folder, fcntl.F_GETPATH, bytes(1024)).rstrip(b"\0")


@contextmanager
def _folder(path: Path | str, parent: int | None = None) -> Generator[int]:
    """An open folder, reached through no link at all."""
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW_ANY | os.O_CLOEXEC, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)
