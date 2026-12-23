"""The disk space a folder uses."""

import errno
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

BLOCK = 512  # the unit of st_blocks, whatever the disk's own block size is


class Stopped(Exception):
    """The caller asked to stop."""


@dataclass
class Measured:
    bytes: int = 0
    unreadable: list[tuple[str, str]] = field(default_factory=list)  # (path, reason)
    mounts: list[str] = field(default_factory=list)  # folders in it that are on another disk; they are not counted


def why(error: OSError) -> str:
    """A reason for the user. macOS answers EPERM, not EACCES, when its privacy settings block a folder."""
    if error.errno == errno.EPERM:
        return ("macOS does not allow it: see System Settings > Privacy & Security > Files and Folders, "
                "or Full Disk Access")
    if error.errno == errno.EACCES:
        return "cannot be read: permission denied"
    return error.strerror or type(error).__name__


def measure(path: Path, seen: set[tuple[int, int]], stop: Callable[[], bool],
            progress: Callable[[int], None]) -> Measured:
    """The space `path` and everything in it use, without following a link or leaving its disk. A file with several
    hard links counts once per `seen`, the set all the folders of one scan share. `progress` gets the bytes of each
    file and folder; `stop` is asked before each one and ends the walk with Stopped."""
    found = Measured()
    device = os.lstat(path).st_dev
    folders = [str(path)]

    def count(info: os.stat_result):
        size = info.st_blocks * BLOCK
        if info.st_nlink > 1 and not stat.S_ISDIR(info.st_mode):
            key = (info.st_dev, info.st_ino)
            size = 0 if key in seen else size
            seen.add(key)
        found.bytes += size
        progress(size)

    if stop():
        raise Stopped
    root = os.lstat(path)
    count(root)
    if not stat.S_ISDIR(root.st_mode):
        return found
    while folders:
        folder = folders.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    if stop():
                        raise Stopped
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue  # removed by its own program while we look
                    if info.st_dev != device:
                        found.mounts.append(entry.path)
                        continue
                    count(info)
                    if stat.S_ISDIR(info.st_mode):
                        folders.append(entry.path)
        except FileNotFoundError:
            continue
        except OSError as e:
            found.unreadable.append((folder, why(e)))
    return found
