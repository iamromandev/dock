"""Which files denoise takes and where the clean file goes: <stem>.clean.<ext> in the out folder, never an existing file."""

import os

from plugkit import files
from plugkit.cancel import Failure

SUPPORTED = (".wav", ".mp3", ".m4a", ".flac", ".ogg", ".mp4", ".mov", ".mkv", ".webm")
MAX_STEM_BYTES = 150  # leaves room for .clean-N, the extension and the .part name inside a 255-byte file name
USAGE = -32602


def extension(name):
    """The lowercase extension of `name` if denoise takes it, else Failure listing the ones it does."""
    ext = os.path.splitext(name)[1].lower()
    if ext not in SUPPORTED:
        raise Failure(f"denoise takes {', '.join(SUPPORTED)} files, not {ext or 'a file without an extension'}", USAGE)
    return ext


def cut(stem):
    return stem.encode()[:MAX_STEM_BYTES].decode(errors="ignore") or "audio"


def output(stem, ext, cwd, override=None):
    """The first free path for the clean file: `<stem>.clean<ext>`, then `<stem>.clean-2<ext>`... With `override` (the
    -o name) that name instead, given `ext` when it lacks it."""
    if override:
        name = files.plain_name(override, "output")
        if not name.lower().endswith(ext):
            name += ext
        base, ext = name[: -len(ext)], name[-len(ext) :]  # keeps the case the user wrote
    else:
        base = f"{cut(stem)}.clean"
    n = 1
    while True:
        path = os.path.join(cwd, f"{base}-{n}{ext}" if n > 1 else f"{base}{ext}")
        if not os.path.lexists(path):
            return path
        n += 1
