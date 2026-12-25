"""Text that a third party wrote, made safe to show."""

from __future__ import annotations

import re
import unicodedata

REPLACEMENT = "\ufffd"

# Unicode format characters (category Cf: bidi overrides and isolates, zero-width and invisible marks, tags) and the line
# and paragraph separators (Zl, Zp) are replaced too: they reorder or hide what a user reads, or end a line on some
# terminals. Kept: ZWJ, which glues emoji sequences, and ZWNJ, which Persian and Indic words need. Neither moves or
# hides anything. Variation selectors are marks (Mn), not format characters, so they stay without a rule.
JOINERS = "\u200c\u200d"
_HIDDEN = {"Cf", "Zl", "Zp"}

_SURROGATES = re.compile("[\ud800-\udfff]")
_CONTROL = {c: REPLACEMENT for c in [*range(0x20), 0x7F, *range(0x80, 0xA0)]}
# one translation table per (newlines, tabs): sanitize runs on every string of every update
_TABLES = {}
for _newlines in (False, True):
    for _tabs in (False, True):
        _table = dict(_CONTROL)
        if _newlines:
            del _table[ord("\n")]
        if _tabs:
            _table[ord("\t")] = "    "
        _TABLES[(_newlines, _tabs)] = _table


def sanitize(text: str, *, newlines: bool = False, tabs: bool = False) -> str:
    """`text` with C0, DEL and C1 controls (ESC included), format characters (but ZWJ and ZWNJ), line and paragraph
    separators replaced by U+FFFD; `\\n` kept when `newlines`, `\\t` shown as 4 spaces when `tabs`."""
    if text.isprintable():  # nothing to replace: the common case, and the cheap one
        return text
    text = _SURROGATES.sub(
        REPLACEMENT, text.translate(_TABLES[(newlines, tabs)])
    )  # a lone one can not be encoded
    if text.isascii():
        return text
    return "".join(
        REPLACEMENT if unicodedata.category(c) in _HIDDEN and c not in JOINERS else c for c in text
    )
