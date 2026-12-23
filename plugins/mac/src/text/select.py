"""Reading which items of a numbered list the user chose."""

import re
from collections.abc import Collection


class Wrong(ValueError):
    """What is wrong with the answer, for the user."""


def parse(text: str, count: int, blocked: Collection[int] = ()) -> list[int] | None:
    """The chosen numbers of a list of `count` items, sorted: from `all`, `none`, or numbers and ranges such as
    1,3-5. None for an empty answer, which keeps the default. The `blocked` items are in use: `all` leaves them out,
    and naming one is wrong."""
    text = text.strip()
    if not text:
        return None
    if text.lower() == "none":
        return []
    if text.lower() == "all":
        return [n for n in range(1, count + 1) if n not in blocked]
    chosen: set[int] = set()
    for word in (w.strip() for w in text.split(",")):
        match = re.fullmatch(r"([0-9]{1,6})(?:-([0-9]{1,6}))?", word)
        first, last = (int(match[1]), int(match[2] or match[1])) if match else (0, 0)
        if not 1 <= first <= last <= count:
            raise Wrong(f"{word[:40]!r} is not a choice: type numbers from 1 to {count} such as 1,3-5, or all, or none")
        chosen |= set(range(first, last + 1))
    for n in sorted(chosen):
        if n in blocked:
            raise Wrong(f"{n} is in use and cannot be chosen")
    return sorted(chosen)
