"""Protocol rules that JSON Schema cannot express. Each works on a message that already passed its schema."""

from __future__ import annotations

import unicodedata


def check_form(params: dict) -> list[str]:
    """Problems with a form request's params: repeated field names, a choice default not among its choices."""
    errors: list[str] = []
    seen: set[str] = set()
    for field in params.get("fields", []):
        name = field["name"]
        if name in seen:
            errors.append(f"form field name {name!r} repeated")
        seen.add(name)
        if field["type"] == "choice" and "default" in field and field["default"] not in field["choices"]:
            errors.append(f"choice field {name!r}: default {field['default']!r} not in choices")
    return errors


def _hidden(c: str) -> bool:
    """A character the host replaces in every text: controls, format characters but the two joiners, separators."""
    return unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") and c not in "\u200c\u200d"


def check_pick(params: dict) -> list[str]:
    """Problems with a pick request's params: a repeated key or one the host would change, a row without exactly one
    cell per column, a size such as 5.0 (a whole number to JSON Schema, not to the host)."""
    errors: list[str] = []
    seen: set[str] = set()
    columns = len(params["columns"])
    for row in params["rows"]:
        key, cells = row["key"], len(row["cells"])
        if key in seen:
            errors.append(f"pick row key {key!r} repeated")
        seen.add(key)
        if any(map(_hidden, key)):
            errors.append(f"pick row key {key!r} has a character the host does not show")
        if isinstance(row.get("size"), float):
            errors.append(f"pick row {key!r}: size {row['size']} is not a whole number")
        if cells != columns:
            errors.append(f"pick row {key!r}: {cells} cells for {columns} columns")
    return errors


class Areas:
    """Counts the areas (bar, table, panel) a plugin opens during one invoke; the limit is 32.

    A (kind, id) pair opens an area the first time it is seen, and again after a clear for it. A clear never
    lowers the count.
    """

    LIMIT = 32
    KINDS = ("bar", "table", "panel")

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self._open: set[tuple[str, str]] = set()
        self._opened = 0

    def see(self, msg: dict) -> str | None:
        """Feed one incoming notification; an error message when it opens an area past the limit."""
        method, params = msg.get("method"), msg.get("params", {})
        if method == "clear":
            self._open.discard((params["kind"], params["id"]))
            return None
        if method not in self.KINDS or (method, params["id"]) in self._open:
            return None
        self._open.add((method, params["id"]))
        self._opened += 1
        if self._opened > self.LIMIT:
            return f"{self._opened} areas opened in one invoke; the limit is {self.LIMIT} areas"
        return None
