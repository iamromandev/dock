"""Page bytes to text: the charset of the header, then a <meta> tag in the first 4 KB, then UTF-8 with replacement."""

import codecs
import re

META = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9_.:-]+)""", re.IGNORECASE)
HEAD = 4096


def known(name):
    """The codec for `name` if it is a real text encoding (not hex, zlib, rot13 and the like) and not utf-7, whose
    plus-sequences can hide markup from a filter."""
    try:
        info = codecs.lookup(name)
    except (LookupError, ValueError):
        return None
    if not getattr(info, "_is_text_encoding", False) or info.name == "utf-7":
        return None
    return info.name


def decode(body, charset):
    """`body` as text. A charset that is unknown, or that cannot decode the bytes, is skipped for the next source."""
    if body.startswith(codecs.BOM_UTF8):
        return body[len(codecs.BOM_UTF8):].decode("utf-8", errors="replace")
    meta = META.search(body[:HEAD])
    for name in (charset, meta.group(1).decode("ascii") if meta else None):
        codec = known(name) if name else None
        if codec:
            try:
                return body.decode(codec)
            except (UnicodeError, LookupError):
                continue
    return body.decode("utf-8", errors="replace")
