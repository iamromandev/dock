"""Where the notes file goes. Copied from plugins/dub (plugins cannot import each other), with the `-clips` suffix and
.md in place of `-<to>` and the video extension.

A new name in the out folder, never an existing file."""

import os
import re
import secrets
import stat
import time

from plugkit.cancel import Cancelled, Failure

MAX_STEM_BYTES = 150  # leaves room for -clips-N, the extension and the .part name inside a 255-byte file name
MAX_LINK_TRIES = 100
STALE_SECONDS = 24 * 3600
PART = re.compile(r"\.[^/]+(?:-clips(?:-\d+)?\.md|-clip-\d+\.mp4)\.[0-9a-f]{8}\.part")  # make_part's names


def cut(stem):
    return stem.encode()[:MAX_STEM_BYTES].decode(errors="ignore")


def reserve_set(out_dir, stem, n):
    """The first base (`stem`, `stem-2`, ...) for which <base>-clip-1..n.mp4 and <base>-clips.md are all free."""
    root = cut(stem)
    k = 1
    while True:
        base = f"{root}-{k}" if k > 1 else root
        names = [f"{base}-clip-{i}.mp4" for i in range(1, n + 1)] + [f"{base}-clips.md"]
        if not any(os.path.lexists(os.path.join(out_dir, name)) for name in names):
            return base
        k += 1


def make_part(out_dir, final):
    """A new, empty .part file only this run owns: its name is random and it is created exclusively, never through a link."""
    for _ in range(10):
        part = os.path.join(out_dir, f".{os.path.basename(final)}.{secrets.token_hex(4)}.part")
        try:
            os.close(os.open(part, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o644))
        except FileExistsError:
            continue
        except OSError as e:
            raise Failure(f"clip: cannot write {os.path.basename(final)}: {e.strerror or e}") from None
        return part
    raise Failure(f"clip: cannot create a temporary file for {os.path.basename(final)}")


def remove(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def publish(part, final, call, again, check=True):
    """Links `part` to `final` (the next free name from `again()` if that one appeared meanwhile; never replacing a
    file), removes the part and returns the final path. Held under the call lock, after the cancel check (skipped with
    `check=False`, to save the notes of a cancelled run)."""
    with call.lock:
        if check and call.cancelled():
            raise Cancelled()
        for _ in range(MAX_LINK_TRIES):
            try:
                os.link(part, final)
            except FileExistsError:
                final = again()
                continue
            except OSError as e:
                raise Failure(f"clip: cannot write {os.path.basename(final)}: {e.strerror or e}") from None
            remove(part)
            return final
    raise Failure("clip: no free output name found")


def sweep_parts(out_dir):
    """Removes this plugin's own .part files that are plain files older than 24 hours, left by a run that was killed.
    Links, other names and newer files stay."""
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
