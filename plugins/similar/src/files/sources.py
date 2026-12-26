"""The images a run works on: the named files, and the images of the named folders. Carried over from the describe
plugin's module of the same name: a fix in one has to be made in the others."""

import os
import stat
import unicodedata
from dataclasses import dataclass

from plugkit import files as kit
from plugkit.cancel import Failure

SUFFIXES = (".heic", ".heif", ".jpg", ".jpeg", ".png", ".webp", ".tif", ".tiff", ".avif")
MAX_BYTES = 100_000_000  # of one image file
TOO_LARGE = "over 100 MB"
BAD_NAME = "name is not UTF-8"
OF_FOLDERS = (LOCKED_FOLDER, BAD_FOLDER) = ("folder cannot be read", "folder name is not UTF-8")
BIDI = dict.fromkeys([0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)])


@dataclass(frozen=True)
class Source:
    path: str
    shown: str  # safe to print
    stem: str  # the file name without its extension, as it is on disk
    folder: str  # where it lies in the named folder, "" at the top
    size: int


def safe(text):
    """`text` as one clean line: a file name may hold newlines, control characters or bytes that are not UTF-8."""
    text = text.encode("utf-8", "replace").decode().translate(BIDI).replace("\n", " ")
    return "".join(c for c in text if unicodedata.category(c) != "Cc")


def _utf8(name):
    try:
        name.encode()
    except UnicodeEncodeError:
        return False
    return True


def _key(path, status):
    """What tells whether two paths are the same file. The path alone does not, on a disk that ignores case; the inode
    alone does not either, since two hard links are two files to the user. `path` has no links in it."""
    return status.st_dev, status.st_ino, unicodedata.normalize("NFC", path).casefold()


def _listing(folder):
    """(name, kind, status of an image) of what is in the folder, in name order; hidden names and links are left out."""
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)  # not a link swapped in meanwhile
    try:
        with os.scandir(fd) as entries:
            found = []
            for entry in entries:
                if entry.name.startswith(".") or entry.is_symlink():
                    continue
                kind, status = "", None
                if entry.is_dir(follow_symlinks=False):
                    kind = "folder" if _utf8(entry.name) else "bad folder"
                elif entry.is_file(follow_symlinks=False):
                    if os.path.splitext(entry.name)[1].lower() not in SUFFIXES:
                        kind = "other"
                    elif not _utf8(entry.name):
                        kind = "bad name"
                    else:
                        try:
                            kind, status = "image", entry.stat(follow_symlinks=False)
                        except OSError:
                            kind = "unreadable"
                found.append((entry.name, kind, status))
    finally:
        os.close(fd)
    return sorted(found, key=lambda one: one[0])


def find(names, in_dir, work, subfolders, most, check):
    """(the images in the order of the sorted names, the name of the folder if exactly one folder was all that was
    named, the number of other files in the folders, (shown name, reason) for each file left out). A file named twice
    is used once and a folder is visited once; `check` raises Cancelled. A file that can't be used fails the run when
    it is the only name. Raises Failure."""
    base = in_dir or work
    if not base:
        raise Failure("similar needs the in folder (the host sent no in_dir)")
    roots = [os.path.realpath(r) for r in (in_dir, work) if r]
    sources, skipped, seen, others, folder_name = [], [], set(), 0, None
    visited = set()  # folders
    images = 0

    def fresh(key):
        """Whether this file was not met before; counts it against the limit."""
        nonlocal images
        if key in seen:
            return False
        seen.add(key)
        images += 1
        if images > most:
            raise Failure(f"similar: more than {most} images (DOCK_SIMILAR_MAX_FILES): name fewer files "
                          "or a smaller folder")
        return True

    def add(path, shown, name, sub, size):
        if size > MAX_BYTES:
            skipped.append((shown, TOO_LARGE))
        else:
            sources.append(Source(path, shown, os.path.splitext(name)[0], sub, size))

    def walk(top, label):
        nonlocal others
        stack = [""]  # a stack, not recursion: a deep tree must not end the run
        while stack:
            check()
            sub = stack.pop()
            folder = os.path.join(top, sub) if sub else top
            try:
                status = os.lstat(folder)
                if (status.st_dev, status.st_ino) in visited:  # named folders can overlap
                    continue
                visited.add((status.st_dev, status.st_ino))
                inside = _listing(folder)
            except OSError:
                skipped.append((safe(os.path.join(label, sub) or os.path.basename(top)), LOCKED_FOLDER))
                continue
            below = []
            for name, kind, status in inside:
                check()
                relative = os.path.join(sub, name)
                shown = safe(os.path.join(label, relative))
                path = os.path.join(top, relative)
                if kind == "folder" and subfolders:
                    below.append(relative)
                elif kind == "other":
                    others += 1
                elif kind == "bad folder" and subfolders:
                    skipped.append((shown, BAD_FOLDER))
                elif kind == "bad name":
                    skipped.append((shown, BAD_NAME))
                elif kind == "unreadable":
                    skipped.append((shown, "cannot be read"))
                elif status and fresh(_key(path, status)):
                    add(path, shown, name, sub, status.st_size)
            stack += reversed(below)

    def named(name):
        check()
        if "\0" in name or not _utf8(name):
            raise Failure("similar: a file name must be UTF-8 without NUL characters")
        joined = os.path.join(base, name)
        real = os.path.realpath(joined)
        root = next((root for root in roots if kit.inside(real, root)), None)
        if root is None:
            raise Failure(f"similar: {safe(name)} must be inside the in folder")
        given = os.path.basename(os.path.abspath(joined))
        # an absolute path (a flow passes those) is shown from the in folder on, or by its last name if it is the only one
        if not os.path.isabs(name):
            label = os.path.normpath(name)
        else:
            label = os.path.relpath(real, root) if len(names) > 1 else given
        if os.path.isdir(real):
            # several names: say which folder an image is in
            walk(real, label if len(names) > 1 and real not in roots else "")
            return given or "pictures"
        key, size, reason = real, 0, ""
        try:
            status = os.stat(real)
            key, size = _key(real, status), status.st_size
            if not stat.S_ISREG(status.st_mode):
                reason = "not a file"
            else:
                kit.resolve_source(name, in_dir, work, "similar")
        except FileNotFoundError:
            reason = "no such file"
        except (Failure, OSError):
            reason = "cannot be read"
        if not reason:
            if fresh(key):
                add(real, safe(label), given, "", size)
        elif key not in seen:
            seen.add(key)
            skipped.append((safe(label), reason))
        return None

    for name in sorted(names):  # so that the order in which they are named changes nothing
        folder_name = named(name)
    if len(names) != 1:
        folder_name = None
    elif folder_name is None and skipped:
        shown, reason = skipped[0]
        raise Failure(f"similar: {shown}: {reason}")
    return sources, folder_name, others, skipped
