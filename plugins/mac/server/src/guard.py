"""The checks that decide whether something may be removed. They fail closed: what cannot be checked is refused."""

import os
import stat
from collections.abc import Callable
from pathlib import Path

import apps
import places
import sizes
from inuse import Usage


class Missing(Exception):
    """There is nothing at this path."""


class Unsafe(Exception):
    """Why this path must be left alone."""


def look(home: Path, path: Path, uid: int) -> os.stat_result:
    """What is at `path`, a file or folder of user `uid` below `home`, reached through no link. Every part from the
    home down is looked at, without following it. Raises Missing or Unsafe."""
    parts = path.relative_to(home).parts if path.is_relative_to(home) else ()
    if not parts or ".." in parts:
        raise Unsafe("not inside the home folder")
    here = home
    info = _lstat(here)
    for part in parts:
        if not stat.S_ISDIR(info.st_mode):
            raise Missing
        here = here / part
        info = _lstat(here)
    if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
        raise Unsafe("not a file or folder")
    if info.st_uid != uid:
        raise Unsafe("belongs to another user")
    return info


def _lstat(path: Path) -> os.stat_result:
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        raise Missing from None
    except OSError as e:
        raise Unsafe(sizes.why(e)) from None
    if stat.S_ISLNK(info.st_mode):
        raise Unsafe("reached through a symbolic link")
    return info


def check(item: places.Item, home: Path, uid: int, snapshot: Callable[[bool], Usage]) -> str | None:
    """Why `item` must not be removed now, or None when it may be. The look at the disk comes last, so that as little
    time as possible passes between it and the removal."""
    entry = apps.known(home, item)
    # A large file has no fixed place: its id says that a scan found it in a folder that large.py had checked.
    if not (entry or (item.category == "large" and item.content is not None)
            or any(p.category == item.category and home / p.path == item.path for p in places.PLACES)):
        return "not a place that can be cleaned"
    usage = snapshot(entry or bool(item.apps))
    reason = usage.reason(item.path, item.apps, item.name if entry else None) or usage.mounted(item.path)
    if reason:
        return reason
    try:
        info = look(home, item.path, uid)
    except Missing:
        return "no longer there"
    except Unsafe as e:
        return str(e)
    now = (info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode), info.st_uid)
    if now != (item.device, item.inode, item.kind, item.owner):
        return "changed since the scan"
    if item.content not in (None, (info.st_size, info.st_mtime_ns)):
        return "changed since the scan"
    return None
