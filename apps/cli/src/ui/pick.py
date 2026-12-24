"""`pick` in the terminal: the numbered list, and reading which of its rows the user chose. It takes the cleaned data of
`uimsg.pick`; whoever calls it gives it the way to read an answer and to write a line."""

from __future__ import annotations

import re
from collections.abc import Callable

from hostkit import uimsg

from src.terminal.textwidth import width

FORM_TRIES = 3  # answers a question takes (per field of a plain form) before it gives up
FOLD = " " * 6  # what each further line of a folded one starts with: no numbered row does


class Wrong(ValueError):
    """What is wrong with the answer, for the user."""


def parse(text: str, rows: list[dict]) -> list[str]:
    """The keys of the chosen rows, in list order: from `all`, `none`, or numbers and ranges such as 1,3-5. An empty
    answer takes the ticked rows. The blocked rows can not be chosen: `all` leaves them out, and naming one is wrong."""
    text, count = text.strip(), len(rows)
    if not text:
        return [r["key"] for r in rows if r["ticked"]]
    if text.lower() == "none":
        return []
    if text.lower() == "all":
        return [r["key"] for r in rows if not r["blocked"]]
    chosen: set[int] = set()
    for word in (w.strip() for w in text.split(",")):
        match = re.fullmatch(r"([0-9]{1,6})(?:-([0-9]{1,6}))?", word)
        first, last = (int(match[1]), int(match[2] or match[1])) if match else (0, 0)
        if not 1 <= first <= last <= count:
            raise Wrong(f"{word[:40]!r} is not a choice: type numbers from 1 to {count} such as 1,3-5, or all, or none")
        chosen |= set(range(first, last + 1))
    for n in sorted(chosen):
        if rows[n - 1]["blocked"]:
            raise Wrong(f"{n} cannot be chosen: {rows[n - 1]['blocked']}")
    return [rows[n - 1]["key"] for n in sorted(chosen)]


def _size(count: int) -> str:
    """Bytes as the Finder writes them: 1 kB is 1000 bytes."""
    if count < 1000:
        return f"{count} B"
    value, unit = count / 1000, "kB"
    for larger in ("MB", "GB", "TB"):
        if value < 999.95:  # what is rounded to 1000.0 goes to the next unit
            break
        value, unit = value / 1000, larger
    return f"{value:.1f} {unit}"


def _amount(rows: list[dict]) -> str:
    return f"{_size(sum(r['size'] or 0 for r in rows))} in {len(rows)} item{'' if len(rows) == 1 else 's'}"


def _drawn(text: str) -> int:
    """The columns `text` takes at most: many terminals draw a symbol with an emoji style mark one column wider."""
    return width(text) + text.count("\ufe0f")


def _fold(line: str, cols: int | None) -> list[str]:
    """`line` in parts of at most `cols` columns. The terminal must not wrap it: a name could then fake a row."""
    if not cols or _drawn(line) <= cols:
        return [line]
    out, part, start, used = [], "", "", 0
    for c in line:
        w = _drawn(c)
        if used + w > cols and len(part) > len(start):
            out.append(part)
            part, start, used = FOLD, FOLD, len(FOLD)
        part, used = part + c, used + w
    return [p.rstrip() for p in [*out, part] if p.strip()]  # padding alone makes no line


def lines(data: dict, cols: int | None) -> list[str]:
    """The numbered rows under a header, then the totals of each group and of all, when the rows have sizes."""
    rows = data["rows"]
    grouped, sized = any(r["group"] for r in rows), any(r["size"] is not None for r in rows)
    head = ["#", *(["group"] if grouped else []), *(["size"] if sized else []), "state", *data["columns"]]
    table = [head]
    for n, r in enumerate(rows, 1):
        state = r["blocked"] or ("selected" if r["ticked"] else "not selected")
        size = "" if r["size"] is None else _size(r["size"])
        table.append([str(n), *([r["group"] or ""] if grouped else []), *([size] if sized else []), state, *r["cells"]])
    right = {0} | ({head.index("size")} if sized else set())  # the number and the size
    widths = [max(width(row[c]) for row in table) for c in range(len(head))]
    out = []
    for row in table:
        cells = []
        for c, (cell, w) in enumerate(zip(row, widths, strict=True)):
            pad = " " * (w - width(cell))
            cells.append(pad + cell if c in right else cell if c == len(head) - 1 else cell + pad)
        out.append("  ".join(cells))
    if sized:
        for group in dict.fromkeys(r["group"] for r in rows if r["group"]):
            out.append(f"{group}: {_amount([r for r in rows if r['group'] == group])}")
        selected = sum(r["size"] or 0 for r in rows if r["ticked"])
        out.append(f"total: {_amount(rows)}, {_size(selected)} of it selected")
    return [part for line in out for part in _fold(line, cols)]


def shown(data: dict, cols: int | None) -> list[str]:
    """The title, when there is one, and the list."""
    title = _fold(data["title"], cols) if data["title"] else []
    return [*title, *lines(data, cols)]


def ask(data: dict, read: Callable[[str], str | None], write: Callable[[str], None], cols: int | None) -> dict:
    """Show the list and ask which rows: `{"keys": [...]}`, or `{"eof": True}` when `read` returns None. Nothing is
    asked when no row can be chosen. Without a usable answer after FORM_TRIES tries it raises uimsg.Invalid."""
    for line in shown(data, cols):
        write(line)
    rows = data["rows"]
    if all(r["blocked"] for r in rows):
        return {"keys": []}
    default = ",".join(str(n) for n, r in enumerate(rows, 1) if r["ticked"])
    enter = f"the selected ones ({default})" if default else "none"
    for _ in range(FORM_TRIES):
        text = read(f"Which ones? Numbers such as 1,3-5, or all, or none. Enter takes {enter}: ")
        if text is None:
            return {"eof": True}
        try:
            return {"keys": parse(text, rows)}
        except Wrong as e:
            for part in _fold(str(e), cols):
                write(part)
    raise uimsg.Invalid(f"no usable answer after {FORM_TRIES} tries")
