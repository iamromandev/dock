"""Text sanitising for station fields and stream titles."""

import re
import unicodedata

# ANSI CSI and OSC escape sequences, removed whole so their payload does not leak into the text
_ESCAPES = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?")
_SPACES = "\t\n\r\x0b\x0c"


def clean(s, limit=200):
    """Drop control and format characters (bidi overrides, zero-width) and escape sequences, collapse whitespace, cut to `limit` characters."""
    s = _ESCAPES.sub("", s)
    s = "".join(" " if c in _SPACES else ("" if unicodedata.category(c) in ("Cc", "Cf") else c) for c in s)
    return " ".join(s.split())[:limit].strip()
