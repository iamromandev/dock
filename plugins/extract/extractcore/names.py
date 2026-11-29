"""Names: entry names from an archive, link targets and the new folder's name. Hostile ones raise Failure."""

import os
import re

from dock_plugin.cancel import Failure

MAX_NAME = 4096  # bytes in an entry name
MAX_PART = 255  # bytes in one name component
MAX_DEPTH = 128  # components in an entry name
SUFFIXES = (".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst", ".zip", ".tar", ".tgz", ".tbz2", ".txz", ".tzst",
            ".gz", ".bz2", ".xz", ".zst")
COMPRESSION_SUFFIXES = (".gz", ".bz2", ".xz", ".zst")
TAR_SUFFIXES = (".tar", ".tar.gz", ".tar.bz2", ".tar.xz", ".tar.zst", ".tgz", ".tbz2", ".txz", ".tzst")


def check_name(raw):
    """The normalised relative name ("" for the archive root itself), or Failure for a hostile one."""
    shown = repr(raw[:60])
    if "\0" in raw:
        raise Failure(f"entry name {shown} has a NUL character")
    try:
        size = len(os.fsencode(raw))
    except UnicodeEncodeError:
        raise Failure(f"entry name {shown} is not a valid name") from None
    if size > MAX_NAME:
        raise Failure(f"entry name {shown} is longer than {MAX_NAME} bytes")
    name = raw.replace("\\", "/")
    if name.startswith("/"):
        raise Failure(f"entry name {shown} is an absolute path")
    if re.match(r"[A-Za-z]:", name):
        raise Failure(f"entry name {shown} starts with a drive letter")
    parts = [p for p in name.split("/") if p not in ("", ".")]
    if ".." in parts:
        raise Failure(f"entry name {shown} leaves the destination folder")
    if len(parts) > MAX_DEPTH:
        raise Failure(f"entry name {shown} is deeper than {MAX_DEPTH} folders (the limit)")
    if any(len(os.fsencode(p)) > MAX_PART for p in parts):
        raise Failure(f"entry name {shown} has a part longer than {MAX_PART} bytes")
    return "/".join(parts)


def check_link_target(name, target):
    """A symlink at `name` may point only inside the destination: no absolute target, and `..` only as leading
    parts that stay inside (a `..` after a normal part could pass through another link)."""
    shown = repr(name[:60])
    if not target or "\0" in target or target.startswith("/"):
        raise Failure(f"link {shown} has a target that is empty, absolute or has a NUL character")
    parts = [p for p in target.split("/") if p not in ("", ".")]
    ups = 0
    while ups < len(parts) and parts[ups] == "..":
        ups += 1
    if ".." in parts[ups:] or ups > name.count("/"):
        raise Failure(f"link {shown} points outside the destination folder")


def stem(archive):
    """The archive's name without its suffix (case-insensitive); "archive" when nothing is left."""
    lower = archive.lower()
    for suffix in SUFFIXES:
        if lower.endswith(suffix):
            archive = archive[:-len(suffix)]
            break
    return archive or "archive"


def single_name(archive):
    lower = archive.lower()
    for suffix in COMPRESSION_SUFFIXES:
        if lower.endswith(suffix):
            archive = archive[:-len(suffix)]
            break
    return archive if archive not in ("", ".", "..") else "archive"


def plain_name(name, what):
    if (not name or "/" in name or "\\" in name or "\0" in name or name in (".", "..")
            or len(os.fsencode(name)) > 255):
        raise Failure(f"{what} must be a plain folder name (no slash, at most 255 bytes)")
    return name


def dest_name(archive, wanted, cwd):
    """The new folder's name: `wanted` (must not exist) or the archive's stem with the first free -2, -3 ... added."""
    if wanted:
        plain_name(wanted, "dir")
        if os.path.lexists(os.path.join(cwd, wanted)):
            raise Failure(f"{wanted} already exists")
        return wanted
    base = stem(archive)
    if base in (".", "..") or "\0" in base:
        base = "archive"
    name, n = base, 1
    while os.path.lexists(os.path.join(cwd, name)):
        n += 1
        name = f"{base}-{n}"
    return plain_name(name, "the folder name")
