"""The writer: puts entries into a private folder through directory fds, never through a link."""

import errno
import os

from plugkit.cancel import Failure
from text.names import check_name
from work.checker import Checker, Entry

from .readers import BLOCK, DAMAGE, Damaged


class Extractor:
    """Writes entries into the private folder `temp`, never through a link and never outside it.

    `on_bytes(n)` is told each written block; `stop()` raises Cancelled; `archive_size` (tar and single files, not
    zip) enables the whole-stream ratio check. Links and directory metadata are applied by finish()."""

    def __init__(self, temp, limits, on_bytes, stop, archive_size=None, keep=None):
        self.temp = temp
        self.keep = keep or (lambda name: True)  # which normalised names are extracted
        self.checker = Checker(limits)
        self.limits = limits
        self.on_bytes = on_bytes
        self.stop = stop
        self.archive_size = archive_size
        self.root = os.open(temp, os.O_RDONLY | os.O_DIRECTORY)
        self.fds = [self.root]  # fds[i]: the open folder of the first i parts of the last path asked for (a cache)
        self.cached: list[str] = []
        self.written = 0
        self.dirmeta: dict[tuple, tuple] = {}  # folder parts -> (mode, mtime)
        self.links: list[Entry] = []
        self.files: list[tuple] = []  # parts of the regular files, in archive order

    def close(self):
        for fd in self.fds:
            try:
                os.close(fd)
            except OSError:
                pass
        self.fds = [self.root]
        self.cached = []

    # -- folders through directory fds, so no link is ever followed

    def dir_fd(self, parts):
        """The fd of the folder `parts` (made when missing), owned by the cache: the caller must not close it, and it
        stays valid only until the next call. Folders shared with the previous path are not walked again, so a run
        over many entries costs time in step with the folders it makes, not with their depth."""
        keep = 0
        while keep < len(self.cached) and keep < len(parts) and self.cached[keep] == parts[keep]:
            keep += 1
        while len(self.cached) > keep:
            self.cached.pop()
            os.close(self.fds.pop())
        for part in parts[keep:]:
            try:
                os.mkdir(part, 0o700, dir_fd=self.fds[-1])
            except FileExistsError:
                pass
            self.fds.append(os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=self.fds[-1]))
            self.cached.append(part)
        return self.fds[-1]

    def open_dir(self, parts):  # a private fd for the caller to close (no cache), for a second folder at once
        fd = os.dup(self.root)
        try:
            for part in parts:
                try:
                    os.mkdir(part, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
                nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = nxt
        except BaseException:
            os.close(fd)
            raise
        return fd

    def make_parents(self, parts):
        for i in range(1, len(parts)):
            self.dirmeta.setdefault(tuple(parts[:i]), (None, None))
        self.check_folders()

    def check_folders(self):
        # parents are made implicitly, so one entry can make up to MAX_DEPTH folders: the entry limit caps them too
        if len(self.dirmeta) > self.limits.max_entries:
            raise Failure(f"the archive has more than {self.limits.max_entries} folders "
                           "(limit DOCK_EXTRACT_MAX_ENTRIES)")

    # -- entries

    def add(self, entry):
        """Checks the entry (all of them, kept or not) and writes it if kept. Returns whether it was written."""
        self.stop()
        self.checker.tick()
        probe = check_name(entry.name)
        wanted = self.keep(probe)
        name, parts = self.checker.check(entry, wanted)
        if not name or not wanted:
            return False  # the archive root, or an entry left out by --only
        try:
            if entry.kind == "dir":
                self.make_parents(parts)
                self.dirmeta[tuple(parts)] = (entry.mode, entry.mtime)
                self.check_folders()
                self.dir_fd(parts)
            elif entry.kind == "file":
                self.make_parents(parts)
                self.write_file(parts, entry)
                self.files.append(tuple(parts))
            else:
                self.make_parents(parts)
                self.links.append(entry)
        except OSError as e:
            raise write_error(e) from None
        return True

    def write_file(self, parts, entry):
        fd = os.open(parts[-1], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                     dir_fd=self.dir_fd(parts[:-1]))
        start = self.written
        try:
            with os.fdopen(fd, "wb", closefd=False) as out:
                self.copy(entry, out, start)
            mode = (entry.mode if entry.mode is not None else 0o644) & 0o777 | 0o600
            os.fchmod(fd, mode)
            set_time(fd, entry.mtime)
        finally:
            os.close(fd)

    def copy(self, entry, out, start):
        limits = self.limits
        try:
            src = entry.open()
        except DAMAGE as e:
            raise Damaged(e) from None
        with src:
            while True:
                self.stop()
                try:
                    block = src.read(BLOCK)
                except DAMAGE as e:
                    raise Damaged(e) from None
                if not block:
                    break
                if self.written + len(block) > limits.max_bytes:
                    raise Failure(f"the unpacked data is over {limits.max_bytes} bytes "
                                   "(limit DOCK_EXTRACT_MAX_BYTES)")
                out.write(block)
                self.written += len(block)
                self.on_bytes(len(block))
                self.check_ratio(entry, self.written - start)

    def check_ratio(self, entry, entry_written):
        ratio = self.limits.ratio
        if entry.packed is not None:  # zip: per entry
            if entry_written > BLOCK and entry_written / max(entry.packed, 1) > ratio:
                raise Failure(f"entry {entry.name[:60]!r} unpacks over {ratio}:1 (compression ratio limit)")
        elif self.archive_size is not None and self.written > BLOCK and self.written / max(self.archive_size, 1) > ratio:
            raise Failure(f"the archive unpacks over {ratio}:1 (compression ratio limit)")

    # -- the end

    def finish(self):
        """Makes the links, then applies folder modes and times (deepest first). Returns the regular files' parts."""
        self.stop()
        try:
            for entry in self.links:
                self.stop()
                parts = check_name(entry.name).split("/")
                pfd = self.dir_fd(parts[:-1])
                if entry.kind == "symlink":
                    os.symlink(entry.target or "", parts[-1], dir_fd=pfd)
                else:
                    tparts = check_name(entry.target).split("/")
                    tfd = self.open_dir(tparts[:-1])  # a second folder at once, so not through the cache
                    try:
                        os.link(tparts[-1], parts[-1], src_dir_fd=tfd, dst_dir_fd=pfd, follow_symlinks=False)
                    finally:
                        os.close(tfd)
            self.dirmeta[()] = (0o755, None)
            # Parents sort before their children, and every parent is a key, so the cached path moves one step at a
            # time. A folder's own mode keeps the owner's rwx, so changing a parent first never locks us out.
            for parts in sorted(self.dirmeta):
                self.stop()
                mode, mtime = self.dirmeta[parts]
                fd = self.dir_fd(list(parts))
                os.fchmod(fd, (mode if mode is not None else 0o755) & 0o777 | 0o700)
                set_time(fd, mtime)
        except OSError as e:
            raise write_error(e) from None
        return self.files


def write_error(e, exists=None):
    """A Failure for a filesystem error; `exists` is the name told when the error means it is already there."""
    if e.errno == errno.ENOSPC:
        return Failure("no space left")
    if exists and e.errno in (errno.ENOTEMPTY, errno.EEXIST):
        return Failure(f"{exists} already exists")
    return Failure(f"cannot write the files: {e.strerror or e}")


def set_time(fd, mtime):
    if mtime is None:
        return
    try:
        ns = int(mtime * 1_000_000_000)
        os.utime(fd, ns=(ns, ns))
    except (OSError, OverflowError, ValueError):
        pass  # a time the disk cannot hold is not worth failing for
