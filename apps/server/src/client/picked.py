"""The files a client picked for one run (`picked`): checked, and named as the plugin will see them.

A UsageError names the input, the file and the reason, never the file's folder.
"""

from __future__ import annotations

import os
import stat
import unicodedata

from hostkit.cleantext import sanitize
from hostkit.inputs import UsageError
from hostkit.isolation import Picked, has_control, in_dock_home, is_special

MAX_PICKED = 100
MAX_PATH = 4096  # bytes: following a much longer one takes seconds
MAX_NAME = 255  # bytes: the longest file name Linux takes


def take(raw: object, cmd, inputs: dict | None, enabled: bool, store) -> tuple[dict, list[Picked]]:
    """The inputs that `picked` adds (a file's name, or a list of names) and the files to mount; UsageError when one
    of them cannot be used. `enabled`: the server was started with --pick-files."""
    chosen = _shape(raw)
    if not chosen:
        return {}, []
    if not enabled:
        raise UsageError("this server does not take picked files; start it with --pick-files")
    fields = (cmd.ui or {}).get("fields", {})
    types = {s.name: s.type for s in cmd.inputs or [] if fields.get(s.name, {}).get("widget") == "file"}
    for name, paths in chosen.items():
        shown = sanitize(name)
        if name not in types:
            raise UsageError(f"{shown}: this command has no input of that name that takes a picked file")
        if name in (inputs or {}):
            raise UsageError(f"{shown}: is given both in inputs and in picked")
        if types[name] == "string" and len(paths) != 1:
            raise UsageError(f"{shown}: needs exactly one file")
        if not paths:
            raise UsageError(f"{shown}: needs at least one file")
    if sum(len(paths) for paths in chosen.values()) > MAX_PICKED:
        raise UsageError(f"at most {MAX_PICKED} files can be picked for one run")

    added: dict = {}
    files: list[Picked] = []
    taken: set[str] = set()
    for name, paths in chosen.items():
        names = []
        for path in paths:
            source = _source(name, path, store)
            files.append(Picked(source, _free_name(_name(path), taken)))
            names.append(files[-1].name)
        added[name] = names if types[name] == "list" else names[0]
    return added, files


def _shape(raw: object) -> dict[str, list[str]]:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or not all(
        isinstance(paths, list) and all(isinstance(p, str) for p in paths) for paths in raw.values()
    ):
        raise UsageError("picked must be an object of lists of file paths")
    return raw


def _name(path: str) -> str:
    return os.path.basename(os.path.normpath(path))


def _source(field: str, path: str, store) -> str:
    """The real path of a picked file that the plugin may have."""
    too_long = len(path.encode(errors="surrogatepass")) > MAX_PATH
    name = path.rstrip("/").rpartition("/")[2] if too_long else _name(path)

    def fail(reason: str) -> UsageError:
        shown = sanitize(name[:MAX_NAME]) + ("…" if len(name) > MAX_NAME else "")
        return UsageError(f"{sanitize(field)}: {shown}: {reason}")

    if too_long:
        raise fail(f"has a path longer than {MAX_PATH} bytes")
    unusable = "has a name or path with a character that cannot be used"
    if not _usable(path):
        raise fail(unusable)
    if not os.path.isabs(path):
        raise fail("is not an absolute path")
    real = os.path.realpath(path)
    if not _usable(real):
        raise fail(unusable)
    if is_special(real):
        raise fail("has a special macOS path that cannot be used")
    if name[-1:].isspace() or real[-1:].isspace():  # Docker refuses such a mount
        raise fail("has a name or path that ends in a space")
    if in_dock_home(store, path):
        raise fail("is in dock's own folder")
    try:
        if not stat.S_ISREG(os.stat(real).st_mode):  # before it is opened: opening a device may have an effect
            raise fail("not a file")
        fd = os.open(real, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)  # a FIFO put there since does not block
        try:
            regular = stat.S_ISREG(os.fstat(fd).st_mode)
        finally:
            os.close(fd)
    except (FileNotFoundError, NotADirectoryError):
        raise fail("no such file") from None
    except OSError:
        raise fail("cannot be read") from None
    if not regular:
        raise fail("not a file")
    return real


def _usable(path: str) -> bool:
    try:
        path.encode()
    except UnicodeEncodeError:
        return False
    return not has_control(path)


def _free_name(name: str, taken: set[str]) -> str:
    """`name`, or with -2, -3 ... before its extension when a file of the run has it already, ignoring case."""
    stem, ext = os.path.splitext(name)
    if len(ext.encode()) > MAX_NAME // 2:  # no real extension: cut it like the rest of the name
        stem, ext = name, ""
    n = 1
    while True:
        tail = ext if n == 1 else f"-{n}{ext}"
        found = _cut(stem, MAX_NAME - len(tail.encode())) + tail
        if n == 1:
            found = found.rstrip() or "file"  # a cut may leave a space at the end
        key = unicodedata.normalize("NFC", unicodedata.normalize("NFC", found).casefold())
        if key not in taken:
            taken.add(key)
            return found
        n += 1


def _cut(text: str, limit: int) -> str:
    """The start of `text` that fits `limit` bytes, without half a character."""
    return text.encode()[:limit].decode(errors="ignore")
