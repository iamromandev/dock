"""Copied from plugins/convert (plugins cannot import each other), with a changed name rule.

Where the new file goes: a new name in the out folder, never an existing file."""

import os
import re
import stat
import time

from plugkit.cancel import Failure
from plugkit.files import plain_name

MAX_STEM_BYTES = 150  # leaves room for -N, the extension and the .part name inside a 255-byte file name


def cut(stem):
    return stem.encode()[:MAX_STEM_BYTES].decode(errors="ignore")


def output_path(out_dir, stem, ext, name, src):
    """The new file's path. Without `name`: <stem>-subs.<ext>, then <stem>-subs-2.<ext>, -3 and so on while that path
    exists or is the input. With `name` (.<ext> added if missing): that exact name, or Failure when it exists."""
    source = os.path.realpath(src)
    if name is not None:
        name = plain_name(name, "output")
        suffix = f".{ext}"
        root = name[:-len(suffix)] if name.lower().endswith(suffix) and len(name) > len(suffix) else name
        if len(root.encode()) > MAX_STEM_BYTES:
            raise Failure("output name is too long")
        path = os.path.join(out_dir, root + suffix)
        if os.path.lexists(path) or os.path.realpath(path) == source:
            raise Failure(f"subtitle: {root + suffix} already exists; choose another -o name")
        return path
    root = cut(stem) + "-subs"
    n = 1
    while True:
        path = os.path.join(out_dir, f"{root}{f'-{n}' if n > 1 else ''}.{ext}")
        if not os.path.lexists(path) and os.path.realpath(path) != source:
            return path
        n += 1


STALE_SECONDS = 24 * 3600
PART = re.compile(r"\.[^/]+-subs(?:-\d+)?\.(?:mp4|mov|mkv|webm)\.[0-9a-f]{8}\.part")  # make_part's names for default outputs


def sweep_parts(out_dir):
    """Removes this plugin's own .part files (a default `<stem>-subs[-N].<ext>` name plus 8 hex digits) that are plain files
    older than 24 hours, left by a run that was killed. Links, other names and newer files stay."""
    try:
        names = os.listdir(out_dir)
    except OSError:
        return
    now = time.time()
    for name in names:
        if not PART.fullmatch(name):
            continue
        path = os.path.join(out_dir, name)
        try:
            info = os.lstat(path)
            if stat.S_ISREG(info.st_mode) and now - info.st_mtime > STALE_SECONDS:
                os.unlink(path)
        except OSError:
            pass
