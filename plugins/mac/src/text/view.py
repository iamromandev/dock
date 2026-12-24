"""What the user reads: the list of a scan, the rows to choose from and the result of a clean. All but the rows is sent
as plain text, not as a table message, which dock cuts to the window."""

import re
import unicodedata
from collections.abc import Collection, Sequence

from clients.client import Found, Item, Outcome

from .units import items, size

SKIPPED = 20  # folders that could not be read are named up to this many
LINKED = "frees no space while its other names exist"
HOME = re.compile(r"/Users/(?!Shared/)[^/]+/")  # the container does not know the user's home folder

_WORDS = {"moved": "moved to the Trash", "deleted": "deleted", "skipped": "skipped", "failed": "failed"}


# Characters that Python calls printable, but that show nothing: fillers, blanks and variation selectors.
_BLANK = frozenset(map(chr, (
    0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, *range(0x180B, 0x1810), 0x2800, 0x3164, *range(0xFE00, 0xFE10), 0xFFA0,
    0x16FE4, 0x1D159, *range(0xE0100, 0xE01F0),
)))
_EMOJI_STYLE, _KEYCAP = "\ufe0f", "\u20e3"
_SPACE = "␣"  # for a space that would not be noticed
# A space after another one, or at the start or end of the text or of a part of a path.
_HIDDEN_SPACE = re.compile(r"(?<=[ /]) |\A | (?=/)| \Z")


def clean(text: str) -> str:
    """The text on one line, with everything in it visible. The names of files are not to be trusted: one could add a
    line, fake a row with spaces that wrap in the terminal, or look like another name. What cannot be seen becomes an
    escape such as \\u3164, and a backslash is doubled so that no name can be written like an escape."""
    shown = []
    for n, c in enumerate(text):
        if c == "\\":
            shown.append("\\\\")
        elif c == _SPACE or not c.isprintable() or (c in _BLANK and not _makes_emoji(text, n)):
            shown.append(c.encode("unicode_escape", "surrogatepass").decode() if c != _SPACE else "\\u2423")
        else:
            shown.append(c)
    return _HIDDEN_SPACE.sub(_SPACE, "".join(shown))


def _makes_emoji(text: str, n: int) -> bool:
    """Whether the character at `n` changes how the symbol before it looks, as in the red heart or a keycap."""
    if text[n] != _EMOJI_STYLE or n == 0:
        return False
    before = text[n - 1]
    symbol = unicodedata.category(before) == "So" and unicodedata.east_asian_width(before) != "W"
    return (symbol and before not in _BLANK) or text[n + 1:n + 2] == _KEYCAP


def path(text: str) -> str:
    return clean(HOME.sub("~/", text, count=1) if HOME.match(text) else text)


def label(item: Item) -> str:
    """What to call an item outside the list. Files, caches and logs can share a name, so they get their path."""
    return path(item.path) if item.category in ("large", "apps", "logs") else clean(item.name)


def _state(item: Item) -> str:
    if item.state != "in use":
        return item.state
    reason = clean(item.reason or "")
    return reason if reason.startswith("in use") else f"in use: {reason}"  # it often is "in use by uv"


def _where(item: Item) -> str:
    """The path, and what else there is to know. That comes last, since it can be long."""
    note = f" ({clean(item.reason)})" if item.reason and item.state != "in use" else ""
    return path(item.path) + note


def found(result: Found) -> str:
    """The numbered items with the totals, and what was skipped or left out. Empty when there is none of it."""
    listed = [_table(result.items) + "\n", _totals(result.items) + "\n"] if result.items else []
    return "\n".join(part for part in (*listed, notes(result)) if part)


def rows(found: Sequence[Item]) -> list[dict]:
    """The items as the rows of dock's `pick` question. The key is the number, never the id that removes the item."""
    rows = []
    for n, i in enumerate(found, 1):
        row = {"key": str(n), "cells": [clean(i.name), _where(i)], "group": i.category, "size": i.size}
        rows.append(row | ({"blocked": _state(i)} if i.state == "in use" else {"ticked": i.state == "selected"}))
    return rows


def left_out(count: int) -> str:
    """The note about the smallest items of a list that is too long to choose from."""
    return (f"{count} more item{' was' if count == 1 else 's were'} found and {'is' if count == 1 else 'are'} not in "
            "this list, which has the largest ones. Name a category to see fewer.\n")


def notes(result: Found) -> str:
    """What was skipped or left out of the list. Empty when nothing was."""
    parts = []
    if result.more:
        parts.append(f"{result.more} more file{'' if result.more == 1 else 's'} matched and "
                     f"{'is' if result.more == 1 else 'are'} not in this list. Raise --min-mb or --days, or name a "
                     "smaller folder.")
    if result.skipped:
        lines = [f"  {path(s['path'])}: {clean(s['reason'])}" for s in result.skipped[:SKIPPED]]
        if len(result.skipped) > SKIPPED:
            lines.append(f"  and {len(result.skipped) - SKIPPED} more")
        parts.append("\n".join(["Skipped, and not in the sizes:", *lines]))
    return "\n\n".join(parts) + "\n" if parts else ""


def _only_large(found: Collection[Item]) -> bool:
    """A list of large files has one category and nothing preselected, and each name is the end of its path."""
    return all(i.category == "large" for i in found)


def _table(found: Sequence[Item]) -> str:
    rows = [("#", "category", "name", "size", "state", "path")]
    rows += [(str(n), i.category, clean(i.name), size(i.size), _state(i), _where(i)) for n, i in enumerate(found, 1)]
    if _only_large(found):
        rows = [(number, *rest) for number, _, _, *rest in rows]
    right = (0, len(rows[0]) - 3)  # the number and the size
    widths = [max(len(row[c]) for row in rows) for c in range(len(rows[0]))]
    lines = []
    for row in rows:
        cells = [cell.rjust(w) if c in right else cell.ljust(w)
                 for c, (cell, w) in enumerate(zip(row, widths, strict=True))]
        lines.append("  ".join(cells).rstrip())
    return "\n".join(lines)


def total(found: Collection[Item]) -> int:
    return sum(i.size for i in found)


def _totals(found: Sequence[Item]) -> str:
    everything = f"total: {size(total(found))} in {items(len(found))}"
    if _only_large(found):
        return everything
    lines = []
    for category in dict.fromkeys(i.category for i in found):
        group = [i for i in found if i.category == category]
        lines.append(f"{category}: {size(total(group))} in {items(len(group))}")
    selected = [i for i in found if i.state == "selected"]
    lines.append(f"{everything}, {size(total(selected))} of it selected")
    return "\n".join(lines)


def last_look(chosen: Sequence[Item]) -> str:
    """What is about to be deleted for good."""
    return "\n".join(["", "To be deleted for good:", *(f"  {path(i.path)} ({size(i.size)})" for i in chosen)]) + "\n"


def result(done: Sequence[Outcome]) -> str:
    """A line for each item the user said yes to, then the total."""
    lines = []
    gone = [o for o in done if o.result in ("moved", "deleted")]
    for o in done:
        note = f" ({size(o.bytes)})"
        if o.reason:
            note = f": {clean(o.reason)}"
        elif o.item.linked:
            note = f" ({size(o.bytes)}, but it {LINKED})"
        lines.append(f"{_WORDS[o.result]}: {label(o.item)}{note}")
    count = f"{len(gone)} of {items(len(done))}"
    if not gone:
        lines.append("Nothing was removed.")
    elif all(o.item.linked for o in gone):  # only large files, which always go to the Trash
        lines.append(f"Moved {count} to the Trash. A file with hard links {LINKED}.")
    else:
        amount = f"{count} ({size(sum(o.freed for o in gone))})"
        line = (f"Moved {amount} to the Trash. The space is freed once you empty the Trash."
                if gone[0].result == "moved" else f"Deleted {amount}.")
        if any(o.item.linked for o in gone):
            line += f" Not counted: a file with hard links {LINKED}."
        lines.append(line)
    return "\n".join(lines) + "\n"
