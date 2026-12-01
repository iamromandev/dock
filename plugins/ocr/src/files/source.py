"""Reading the image to recognise."""

import os
import stat

from commands.check import MAX_IMAGE
from plugkit import files as kitfiles
from plugkit.cancel import Failure


def too_big(name, size):
    return Failure(f"{name} is {-(-size // 1_000_000)} MB; the ocr server accepts images up to {MAX_IMAGE // 1_000_000} MB")


SUPPORTED = "png, jpg, webp, tiff, pdf"


def sniff(head):
    """The type of a file from its first bytes, or None."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head.startswith((b"II*\x00", b"MM\x00*")):
        return "tiff"
    if head.startswith(b"%PDF-"):
        return "pdf"
    return None


def read_source(name, in_dir, work):
    """Returns (kind, bytes) of a PNG or JPEG file in the in folder; raises Failure."""
    real = kitfiles.resolve_source(name, in_dir, work, "ocr")
    try:
        # O_NONBLOCK: opening a FIFO must not wait for a writer; O_NOFOLLOW: no symlink swapped in after the check
        fd = os.open(real, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                raise Failure(f"{name} is not a file in the in folder")
            if info.st_size > MAX_IMAGE:
                raise too_big(name, info.st_size)
            data = b""
            while len(data) <= MAX_IMAGE:
                block = os.read(fd, MAX_IMAGE + 1 - len(data))
                if not block:
                    break
                data += block
        finally:
            os.close(fd)
    except OSError as e:
        raise Failure(f"cannot read {name}: {e.strerror or e}") from None
    if len(data) > MAX_IMAGE:
        raise too_big(name, len(data))
    kind = sniff(data[:16])
    if kind is None:
        raise Failure(f"{name} is not a supported file; supported types are {SUPPORTED}")
    if kind == "pdf":
        raise Failure("PDF support is not ready yet")  # phase 3
    if kind in ("webp", "tiff"):
        raise Failure(f"{kind.upper()} images are not supported yet; use png or jpg")  # phase 3
    return kind, data
