"""Where the converted file goes: a new name in the out folder, never an existing file."""

import os

from plugkit.cancel import Failure
from plugkit.files import plain_name

MAX_STEM_BYTES = 150  # leaves room for -N, the extension and the .part name inside a 255-byte file name


def cut(stem):
    return stem.encode()[:MAX_STEM_BYTES].decode(errors="ignore")


def output_path(out_dir, stem, to, name, src):
    """The new file's path: <stem>.<to>, or `name` with .<to> added if it does not end with it; <base>-1, -2 and so on
    when that path exists or is the input."""
    if name is not None:
        name = plain_name(name, "output")
        ext = f".{to}"
        base = name if name.lower().endswith(ext) and len(name) > len(ext) else name + ext
        root, suffix = base[:-len(ext)], base[-len(ext):]
    else:
        root, suffix = stem, f".{to}"
    if name is not None and len(root.encode()) > MAX_STEM_BYTES:
        raise Failure("output name is too long")
    root = cut(root)
    source = os.path.realpath(src)
    n = 0
    while True:
        path = os.path.join(out_dir, f"{root}{f'-{n}' if n else ''}{suffix}")
        if not os.path.lexists(path) and os.path.realpath(path) != source:
            return path
        n += 1
