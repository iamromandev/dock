"""Where results go: new names in the out folder, never an existing file. A run that ends with an exception
leaves the out folder as it was."""

import errno
import os
import secrets

from plugkit.cancel import Cancelled, Failure

MAX_NAME = 255  # bytes of one file name
MAX_TRIES = 10_000  # numbered names tried; above the images of one run


def _cut(stem, tail):
    """`stem` + `tail`, the stem cut on a character boundary so that the name fits."""
    room = MAX_NAME - len(tail.encode())
    return stem.encode()[:room].decode(errors="ignore") + tail


def _names(stem, extension):
    """The name, then the name with -2, -3 and so on."""
    for n in range(1, MAX_TRIES + 1):
        yield _cut(stem, f"{f'-{n}' if n > 1 else ''}{extension}")


def _failure(error):
    if error.errno in (errno.ENOSPC, errno.EDQUOT):
        return Failure("picture: the disk is full")
    return Failure(f"picture: cannot write to the out folder: {error.strerror or type(error).__name__}")


def _identity(status):
    return status.st_dev, status.st_ino


def _remove(remove, path, identity):
    """Removes what this run made at `path`, unless the user has put something else there since."""
    try:
        if _identity(os.lstat(path)) == identity:
            remove(path)
    except OSError:
        pass


class Results:
    """The parts, results and folders of one run. Everything that creates, links or removes holds the call lock,
    so a cancel never lands halfway. As a context manager it discards when the block raises."""

    def __init__(self, cwd, call):
        self.top = cwd  # where results go: the out folder, or the new folder once folder() made it
        self.call = call
        # path -> _identity of what this run made there
        self.parts: dict[str, tuple[int, int]] = {}
        self.published: dict[str, tuple[int, int]] = {}
        self.folders: dict[str, tuple[int, int]] = {}  # each after its parent
        self.subs: dict[tuple[str, str], str] = {}  # (parent, name asked for) -> the folder made for it

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None:
            self.discard()
        return False

    def _stop_if_cancelled(self):
        if self.call.cancelled():
            raise Cancelled()

    def _new_folder(self, parent, name):
        """Makes `name` (or name-2 and so on) in `parent`: always a folder of this run, never one that was there."""
        for candidate in _names(name, ""):
            path = os.path.join(parent, candidate)
            try:
                os.mkdir(path, 0o755)
                self.folders[path] = _identity(os.lstat(path))
            except FileExistsError:
                continue
            except OSError as e:
                raise _failure(e) from None
            return path
        raise Failure("picture: no free folder name found")

    def folder(self, name):
        """Makes the new folder that all later files go into."""
        with self.call.lock:
            self._stop_if_cancelled()
            self.top = self._new_folder(self.top, name)

    def part(self):
        """(path, fd) of a new, empty, hidden file only this run owns. The caller closes the fd."""
        with self.call.lock:
            self._stop_if_cancelled()
            path = os.path.join(self.top, f".picture-{secrets.token_hex(8)}.part")
            try:
                fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
            except OSError as e:
                raise _failure(e) from None
            self.parts[path] = _identity(os.fstat(fd))
            return path, fd

    def publish(self, part, sub, stem, ext):
        """Links `part` to the first free name of <stem>.<ext> in the subfolder `sub`, removes the part and
        returns the path."""
        extension = "." + ext.lstrip(".")
        with self.call.lock:
            self._stop_if_cancelled()
            parent = self.top
            for name in sub.split("/") if sub else ():
                if (parent, name) not in self.subs:
                    self.subs[parent, name] = self._new_folder(parent, name)
                parent = self.subs[parent, name]
            for candidate in _names(stem, extension):
                final = os.path.join(parent, candidate)
                try:
                    os.link(part, final)  # fails on a taken name, also one that appeared a moment ago
                except FileExistsError:
                    continue
                except OSError as e:
                    raise _failure(e) from None
                self.published[final] = self.parts[part]  # a hard link has the inode of the part
                _remove(os.unlink, part, self.parts.pop(part))
                return final
        raise Failure("picture: no free output name found")

    def drop(self, part):
        with self.call.lock:
            _remove(os.unlink, part, self.parts.pop(part, None))

    def discard(self):
        """Removes what this run made, and nothing else: files first, then its folders, deepest first, if empty."""
        with self.call.lock:
            for path, identity in (*self.parts.items(), *self.published.items()):
                _remove(os.unlink, path, identity)
            for path, identity in reversed(self.folders.items()):
                _remove(os.rmdir, path, identity)
            self.parts.clear()
            self.published.clear()
            self.folders.clear()
            self.subs.clear()
