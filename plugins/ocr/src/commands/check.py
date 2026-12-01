"""The inputs of the ocr command: checked before any work is done."""

import os

from plugkit import files
from plugkit.cancel import Failure

FORMATS = ("md", "txt")
MAX_IMAGE = 20_000_000  # bytes of one image; the host server refuses bodies over 28 MB and base64 adds a third


def check(inputs, cwd):
    """Returns (format, output path) or raises Failure (told to the user, exit_code 1)."""
    fmt = inputs.get("format") or "md"
    if fmt not in FORMATS:
        raise Failure(f"format must be one of {', '.join(FORMATS)}")
    name = inputs.get("output")
    if name is None:
        stem = os.path.splitext(os.path.basename(inputs["file"]))[0]
        name = f"{stem}.{fmt}"
    elif not name or name in (".", ".."):
        raise Failure("output must be a file name")
    files.plain_name(name, "output", 240)
    if not os.path.splitext(name)[1]:
        name += f".{fmt}"
    path = os.path.join(cwd, name)
    files.Outputs.check([path])
    return fmt, path
