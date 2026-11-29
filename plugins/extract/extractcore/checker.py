"""The safety checks over a run's entries (no disk access), and the limits of a run."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from dock_plugin.cancel import Failure

from .names import check_link_target, check_name

DEFAULT_MAX_BYTES = 10 * 1024**3
DEFAULT_MAX_ENTRIES = 100_000
RATIO = 1000  # unpacked : packed


@dataclass
class Entry:
    """One archive member. `open()` gives a readable (and closable) body of a file; it is called once, in order."""

    name: str
    kind: str  # file | dir | symlink | hardlink | special
    size: int | None = 0  # declared; never trusted; None when unknown (a single compressed file)
    mode: int | None = None
    mtime: float | None = None
    target: str | None = None  # symlinks and hard links
    encrypted: str | None = None  # None | "zipcrypto" | "aes"
    packed: int | None = None  # compressed size, for the per-entry ratio (zip)
    problem: str | None = None  # why the entry cannot be read (a symlink's target); the checks refuse it with this
    open: Callable[[], Any] | None = field(default=None, repr=False)


@dataclass
class Limits:
    max_bytes: int
    max_entries: int
    ratio: int = RATIO


def too_many_entries(limits):
    return f"the archive has more than {limits.max_entries} entries (limit DOCK_EXTRACT_MAX_ENTRIES)"


def check_declared(total, limits):
    if total and total > limits.max_bytes:
        raise Failure(f"the archive unpacks to {total} bytes (limit DOCK_EXTRACT_MAX_BYTES {limits.max_bytes})")


class Checker:
    """The safety checks over a run's entries, in archive order and without touching the disk: names, kinds, link
    targets, collisions and the entry count. `check` raises Failure for an entry that must be refused; the state
    (names seen, regular files) is the same whether the entries are then listed or written."""

    def __init__(self, limits):
        self.limits = limits
        self.count = 0
        self.seen: dict[str, str] = {}  # casefolded path of every entry -> its kind
        self.dirs: set[str] = set()  # casefolded paths that are a folder (explicit or a parent)
        self.regular: set[tuple] = set()  # parts of every regular file seen
        self.kept: set[tuple] = set()  # parts of the regular files that are kept (not filtered out)

    def tick(self):
        self.count += 1
        if self.count > self.limits.max_entries:
            raise Failure(too_many_entries(self.limits))

    def check(self, entry, keep=True):
        """The normalised name and its parts (("", []) for the archive root)."""
        name = check_name(entry.name)
        shown = repr(entry.name[:60])
        if entry.problem:
            raise Failure(entry.problem)
        if entry.kind == "special":
            raise Failure(f"entry {shown} is a device, a pipe or another special file")
        if not name:
            if entry.kind != "dir":  # not skipped: its body would still be read
                raise Failure(f"entry {shown} is not a folder but is named like the archive root")
            return "", []
        parts = name.split("/")
        self.collide(name, parts, entry.kind, shown)
        if entry.kind == "symlink":
            if entry.target is not None or not entry.encrypted:  # an unread encrypted link has no target to check
                check_link_target(name, entry.target or "")
        elif entry.kind == "hardlink":
            target = tuple(check_name(entry.target or "").split("/"))
            if target not in self.regular:
                raise Failure(f"hard link {shown} points to something that is not a regular file already unpacked")
            if keep and target not in self.kept:
                raise Failure(f"hard link {shown} points to {entry.target[:60]!r}, which --only left out")
        elif entry.kind == "file":
            self.regular.add(tuple(parts))
            if keep:
                self.kept.add(tuple(parts))
        return name, parts

    def collide(self, name, parts, kind, shown):
        key = name.casefold()
        if key in self.seen or (kind != "dir" and key in self.dirs):
            raise Failure(f"entry {shown} collides with another entry of the same name")
        keys = ["/".join(parts[:i]).casefold() for i in range(1, len(parts))]
        for parent in keys:
            if parent in self.seen and self.seen[parent] != "dir":
                raise Failure(f"entry {shown} is inside a name that is a file or a link")
        self.seen[key] = kind
        self.dirs.update(keys)
        if kind == "dir":
            self.dirs.add(key)
