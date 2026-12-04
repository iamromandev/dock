"""Where the dubbed file goes. Copied from plugins/subtitle (plugins cannot import each other), with the `-<to>`
suffix in place of `-subs`, with its sweep of old .part files.

A new name in the out folder, never an existing file."""

import os
import re
import secrets
import stat
import time

from commands.options import VOICES
from plugkit.cancel import Cancelled, Failure
from plugkit.files import plain_name

MAX_STEM_BYTES = 150  # leaves room for -N, the extension and the .part name inside a 255-byte file name
MAX_LINK_TRIES = 100
STALE_SECONDS = 24 * 3600
PART = re.compile(rf"\.[^/]+-(?:{'|'.join(VOICES)})(?:-\d+)?\.(?:mp4|mov|mkv|webm)\.[0-9a-f]{{8}}\.part")  # make_part's names for default outputs


def cut(stem):
    return stem.encode()[:MAX_STEM_BYTES].decode(errors="ignore")


def output_path(out_dir, stem, to, ext, name, src):
    """The new file's path. Without `name`: <stem>-<to>.<ext>, then <stem>-<to>-2.<ext>, -3 and so on while that path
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
            raise Failure(f"dub: {root + suffix} already exists; choose another -o name")
        return path
    root = f"{cut(stem)}-{to}"
    n = 1
    while True:
        path = os.path.join(out_dir, f"{root}{f'-{n}' if n > 1 else ''}.{ext}")
        if not os.path.lexists(path) and os.path.realpath(path) != source:
            return path
        n += 1


def make_part(out_dir, final):
    """A new, empty .part file only this run owns: its name is random and it is created exclusively, never through a link."""
    for _ in range(10):
        part = os.path.join(out_dir, f".{os.path.basename(final)}.{secrets.token_hex(4)}.part")
        try:
            os.close(os.open(part, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o644))
        except FileExistsError:
            continue
        except OSError as e:
            raise Failure(f"dub: cannot write {os.path.basename(final)}: {e.strerror or e}") from None
        return part
    raise Failure(f"dub: cannot create a temporary file for {os.path.basename(final)}")


def remove(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def publish(part, final, call, again):
    """Links `part` to `final` (the next free name from `again()` if that one appeared meanwhile; a Failure from it
    for a taken -o name; never replacing a file), removes the part and returns the final path. Held under the call
    lock, after the cancel check."""
    with call.lock:
        if call.cancelled():
            raise Cancelled()
        for _ in range(MAX_LINK_TRIES):
            try:
                os.link(part, final)
            except FileExistsError:
                final = again()
                continue
            except OSError as e:
                raise Failure(f"dub: cannot write {os.path.basename(final)}: {e.strerror or e}") from None
            remove(part)
            return final
    raise Failure("dub: no free output name found")


def sweep_parts(out_dir):
    """Removes this plugin's own .part files (a default `<stem>-<lang>[-N].<ext>` name plus 8 hex digits) that are plain
    files older than 24 hours, left by a run that was killed. Links, other names and newer files stay."""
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
