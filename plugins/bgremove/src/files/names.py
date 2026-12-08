"""Which images bgremove takes and where the cutout goes: <stem>.nobg.png in the out folder, never an existing file."""

import os

from plugkit import files
from plugkit.cancel import Failure

SUPPORTED = (".png", ".jpg", ".jpeg", ".webp")
MAX_STEM_BYTES = 150  # leaves room for .nobg-N, the extension and the .part name inside a 255-byte file name
USAGE = -32602
SPELLINGS = {".jpg": (".jpg", ".jpeg")}  # extensions that mean the same output format


def output_extension(ext, composited):
    """The extension of the result: the input's format (.jpeg becomes .jpg) over a background or blur, else .png."""
    if not composited:
        return ".png"
    return ".jpg" if ext == ".jpeg" else ext


def extension(name):
    """The lowercase extension of `name` if bgremove takes it, else Failure listing the ones it does."""
    ext = os.path.splitext(name)[1].lower()
    if ext not in SUPPORTED:
        raise Failure(f"bgremove takes {', '.join(SUPPORTED)} images, not {ext or 'a file without an extension'}", USAGE)
    return ext


def cut(stem):
    return stem.encode()[:MAX_STEM_BYTES].decode(errors="ignore") or "image"


def output(stem, ext, cwd, override=None):
    """The first free path for the cutout: `<stem>.nobg<ext>`, then `<stem>.nobg-2<ext>`... With `override` (the -o
    name) that name instead, given `ext` when it lacks it."""
    if override:
        name = files.plain_name(override, "output")
        accepted = SPELLINGS.get(ext, (ext,))
        given = next((e for e in accepted if name.lower().endswith(e)), "")
        other = os.path.splitext(name)[1].lower()
        if not given and other in SUPPORTED:
            raise Failure(f"the output name ends in {other}, but the result is {ext}", USAGE)
        if not given:
            name += ext
            given = ext
        base, ext = name[: -len(given)], name[-len(given) :]  # keeps the case the user wrote
        if not base:
            raise Failure(f"the output name needs a name before {ext}", USAGE)
    else:
        base = f"{cut(stem)}.nobg"
    n = 1
    while True:
        path = os.path.join(cwd, f"{base}-{n}{ext}" if n > 1 else f"{base}{ext}")
        if not os.path.lexists(path):
            return path
        n += 1
