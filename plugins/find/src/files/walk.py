"""Which files of a folder are read: the limits, what is skipped and what is only counted."""

import os
from dataclasses import dataclass

from files.load import SUFFIXES
from plugkit import files as kit
from plugkit.cancel import Failure

MAX_TOTAL = 100_000_000  # bytes of all files of one run


@dataclass(frozen=True)
class Found:
    path: str
    shown: str  # relative to the folder searched
    size: int


def _links_below(path, folders):
    """Whether `path` goes through a symbolic link that lies in one of the folders. A link above them (as /tmp is
    on macOS), or a folder that is itself a link, does not count."""
    current = os.sep
    for part in path.split(os.sep):
        if part == "..":
            current = os.path.dirname(current)
        elif part not in ("", "."):
            step = os.path.join(current, part)
            if not os.path.islink(step):
                current = step
                continue
            if any(kit.inside(current, folder) for folder in folders):
                return True
            current = os.path.realpath(step)
    return False


def _target(root, only, work):
    """(the file or folder `only` names, the folder searched that holds it). Raises Failure."""
    if "\0" in only:
        raise Failure("path must be a name without NUL characters")
    named = os.path.abspath(root) + os.sep + only if not os.path.isabs(only) else only
    target = os.path.realpath(named)
    folders = [os.path.realpath(r) for r in (root, work) if r]
    for folder in folders:
        if not kit.inside(target, folder):
            continue
        if _links_below(named, folders):
            raise Failure("path goes through a symbolic link: find does not follow links")
        if any(part.startswith(".") for part in os.path.relpath(target, folder).split(os.sep) if part != "."):
            raise Failure("path is hidden: find skips names that start with a dot")
        if not os.path.exists(target):
            raise Failure("path: no such file or folder")
        if not os.path.isdir(target) and not (os.path.isfile(target) and _supported(target)):
            raise Failure(f"path: find reads {', '.join(SUFFIXES)} files and folders")
        return target, folder
    raise Failure("path must be inside the in folder")


def _supported(name):
    return os.path.splitext(name)[1].lower() in SUFFIXES


def find(root, only, work, max_files, max_bytes, check):
    """The files to read, in name order, the skipped ones as (shown name, reason) and the count of files of other
    types. Hidden names and symbolic links are passed over. `only` limits the run to one file or folder of `root`
    or `work`; `check` raises Cancelled. Raises Failure."""
    found, skipped, others, count, total = [], [], 0, 0, 0
    start, base = _target(root, only, work) if only else (os.path.realpath(root),) * 2

    def shown(path):
        return os.path.relpath(path, base).encode("utf-8", "replace").decode()

    def add(path, size):
        nonlocal count, total
        count += 1
        if count > max_files:
            raise Failure(f"more than {max_files} files to search (DOCK_FIND_MAX_FILES): "
                          "choose a smaller folder or use --path")
        if size > max_bytes:
            skipped.append((shown(path), "too large"))
            return
        total += size
        if total > MAX_TOTAL:
            raise Failure("the files are more than 100 MB together: choose a smaller folder or use --path")
        found.append(Found(path, shown(path), size))

    def kind_of(entry):
        """(what it is, its size). Asked while the folder is open."""
        try:
            entry.name.encode()
        except UnicodeEncodeError:
            return "bad name", 0
        if entry.is_dir(follow_symlinks=False):
            return "folder", 0
        if not entry.is_file(follow_symlinks=False):
            return "", 0
        if not _supported(entry.name):
            return "other", 0
        try:
            return "file", entry.stat(follow_symlinks=False).st_size
        except OSError:
            return "unreadable", 0

    def listing(folder):
        """(name, path, kind, size) of what is in the folder, never of one a link leads to."""
        try:
            fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)  # not a link swapped in meanwhile
            try:
                with os.scandir(fd) as entries:
                    inside = [(e.name, os.path.join(folder, e.name), *kind_of(e)) for e in entries
                              if not (e.name.startswith(".") or e.is_symlink())]
            finally:
                os.close(fd)
        except OSError:
            skipped.append((shown(folder), "cannot be read"))
            return []
        return sorted(inside, reverse=True)  # reversed: taken from the end

    if not os.path.isdir(start):
        add(start, os.path.getsize(start))
        return found, skipped, others
    stack = listing(start)  # a stack, not recursion: a deep tree must not end the run
    while stack:
        check()
        _, path, kind, size = stack.pop()
        if kind == "bad name":
            skipped.append((shown(path), "name is not UTF-8"))
        elif kind == "folder":
            stack += listing(path)
        elif kind == "unreadable":
            skipped.append((shown(path), "cannot be read"))
        elif kind == "other":
            others += 1
        elif kind == "file":
            add(path, size)
    return found, skipped, others
