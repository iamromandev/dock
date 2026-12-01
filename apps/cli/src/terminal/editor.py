"""The inline shell's line editor: a text buffer, how it looks, and the key loop that drives it.

`LineBuffer` and `render` are pure. `LineEditor.readline` is the only part that touches the terminal, through a
`Terminal`: it keeps the prompt on one row (a long line scrolls sideways), so a redraw is "go to column 0,
write the row, clear to the end, put the cursor back".
"""

from __future__ import annotations

from collections.abc import Callable

from hostkit.uimsg import sanitize

from src.terminal import keys
from src.terminal.term import Terminal
from src.terminal.textwidth import cut, width


def _w(c: str) -> int:
    return width(c)


def _zero(c: str) -> bool:
    """Does `c` combine with the character before it? (A newline has no width but is a character of its own.)"""
    return c != "\n" and _w(c) == 0


class LineBuffer:
    """Text and a cursor; the cursor counts code points. Combining marks stay with their base character. The text
    may hold newlines: Home, End, Ctrl-K and Ctrl-U work on the line the cursor is in."""

    def __init__(self):
        self.text = ""
        self.cursor = 0

    def insert(self, s: str) -> None:
        self.text = self.text[:self.cursor] + s + self.text[self.cursor:]
        self.cursor += len(s)

    def set(self, text: str) -> None:
        self.text, self.cursor = text, len(text)

    def _prev(self) -> int:
        i = self.cursor
        if i == 0:
            return 0
        i -= 1
        while i > 0 and _zero(self.text[i]):
            i -= 1
        return i

    def _next(self) -> int:
        i, n = self.cursor, len(self.text)
        if i >= n:
            return n
        i += 1
        while i < n and _zero(self.text[i]):
            i += 1
        return i

    def _boundary(self, i: int) -> int:
        """`i`, or the next place after it that is not between a character and its combining mark."""
        while i < len(self.text) and _zero(self.text[i]):
            i += 1
        return i

    def _line_start(self) -> int:
        return self.text.rfind("\n", 0, self.cursor) + 1

    def _line_end(self) -> int:
        i = self.text.find("\n", self.cursor)
        return len(self.text) if i < 0 else i

    def position(self) -> tuple[list[str], int, int]:
        """(the lines, the cursor's line, its offset in that line)."""
        start = self._line_start()
        return self.text.split("\n"), self.text.count("\n", 0, self.cursor), self.cursor - start

    def left(self) -> None:
        self.cursor = self._prev()

    def right(self) -> None:
        self.cursor = self._next()

    def home(self) -> None:
        self.cursor = self._line_start()

    def end(self) -> None:
        self.cursor = self._line_end()

    def up(self) -> bool:
        """To the same column of the line above; False (and no move) on the first line."""
        start = self._line_start()
        if start == 0:
            return False
        before = self.text.rfind("\n", 0, start - 1) + 1
        self.cursor = self._boundary(before + min(self.cursor - start, start - 1 - before))
        return True

    def down(self) -> bool:
        """To the same column of the line below; False (and no move) on the last line."""
        end = self._line_end()
        if end >= len(self.text):
            return False
        nxt = self.text.find("\n", end + 1)
        nxt = len(self.text) if nxt < 0 else nxt
        self.cursor = self._boundary(end + 1 + min(self.cursor - self._line_start(), nxt - end - 1))
        return True

    def backspace(self) -> None:
        start = self._prev()
        self.text = self.text[:start] + self.text[self.cursor:]
        self.cursor = start

    def delete(self) -> None:
        end = self._next()
        self.text = self.text[:self.cursor] + self.text[end:]

    def kill_end(self) -> None:
        self.text = self.text[:self.cursor] + self.text[self._line_end():]

    def kill_start(self) -> None:
        start = self._line_start()
        self.text = self.text[:start] + self.text[self.cursor:]
        self.cursor = start

    def kill_word(self) -> None:
        """Delete the word before the cursor (and the spaces between it and the cursor)."""
        i = self.cursor
        while i > 0 and self.text[i - 1].isspace():
            i -= 1
        while i > 0 and not self.text[i - 1].isspace():
            i -= 1
        self.text = self.text[:i] + self.text[self.cursor:]
        self.cursor = i


def render(prompt: str, buf: LineBuffer, cols: int) -> tuple[str, int]:
    """(the row to show, the cursor's column). The row is at most `cols - 1` wide so it never wraps: a long
    line scrolls so that the cursor stays visible."""
    text, cursor = buf.text, buf.cursor
    avail = max(1, cols - width(prompt) - 1)
    start = 0
    if width(text) > avail:
        used = 0
        start = cursor
        while start > 0 and used + _w(text[start - 1]) <= avail - 1:
            used += _w(text[start - 1])
            start -= 1
        while start < cursor and _w(text[start]) == 0:  # not a combining mark without its base
            start += 1
    end, used = start, 0
    while end < len(text) and used + _w(text[end]) <= avail:
        used += _w(text[end])
        end += 1
    return prompt + text[start:end], width(prompt) + width(text[start:cursor])


def _columns(items: list[str], cols: int) -> list[str]:
    """`items` packed into rows no wider than `cols`."""
    rows, row = [], ""
    for item in items:
        if row and width(row) + 2 + width(item) > cols:
            rows.append(row)
            row = ""
        row = f"{row}  {item}" if row else item
    return [cut(r, cols) for r in [*rows, row] if r]


def _common_prefix(items: list[str]) -> str:
    first, last = min(items), max(items)
    n = 0
    while n < len(first) and first[n] == last[n]:
        n += 1
    return first[:n]


class _Search:
    """Incremental reverse search: the query, the history index of the match (-1: none yet), and the line to give
    back on Esc."""

    def __init__(self, text: str, cursor: int):
        self.query, self.hit, self.failed = "", -1, False
        self.text, self.cursor = text, cursor

    def prompt(self) -> str:
        return f"({'failed ' if self.failed else ''}reverse-i-search)'{sanitize(self.query)}': "


class LineEditor:
    def __init__(self, term: Terminal, history: list[str], complete: Callable[[str, str], list[str]]):
        self.term = term
        history[:] = [sanitize(h, newlines=True) for h in history]  # a history file may hold anything: it is shown and written back
        self.history = history  # oldest first; Enter appends to it
        self.complete = complete  # (line up to the cursor, word before the cursor) -> matches
        self._prompt = ""
        self._buf = LineBuffer()
        self._search: _Search | None = None  # Ctrl-R is on
        self.dock = None  # a src.ui.dock.Dock: the prompt is its input box and output goes above it

    # drawing -----------------------------------------------------------------------
    def _boxed(self) -> bool:
        """Is the dock on screen? When the terminal got too small for it, the block is taken away and the single
        line prompt is used until it fits again."""
        if self.dock is None:
            return False
        if self.dock.fits():
            return True
        self.dock.hide()
        return False

    def _redraw(self) -> None:
        lines, row, col = self._buf.position()
        cols = self.term.size()[0]
        search = self._search.prompt() if self._search else None
        if search is not None:
            search = cut(search, max(8, cols // 2))
        if self._boxed():
            self.dock.draw(search or "> ", lines, col, row)
            return
        one = LineBuffer()  # one row: every line, a "⏎" at each break (one code point each: the cursor stays right)
        one.insert(self._buf.text.replace("\n", "\u23ce"))
        one.cursor = self._buf.cursor
        line, col = render(search or self._prompt, one, cols)
        self.term.write(f"\r{line}\x1b[K\r" + (f"\x1b[{col}C" if col else ""))

    def _print_task_lines(self) -> bool:
        """What background tasks finished goes above the line being typed; True when the line must be drawn again."""
        if self.dock is None or not self.dock.dirty():
            return False
        if not self._boxed():
            self.term.write("\r\x1b[K")  # the one-line prompt: its row is where the lines start
        self.dock.refresh_tasks()
        return True

    def _erase(self) -> None:
        if self.dock is not None:
            self.dock.hide()
            if self.dock.fits():
                return
        self.term.write("\r\x1b[K")

    # reading -----------------------------------------------------------------------
    def readline(self, prompt: str) -> str:
        """One line, edited at `prompt`. EOFError on Ctrl-D at an empty line, KeyboardInterrupt on Ctrl-C."""
        term, buf = self.term, LineBuffer()
        self._prompt, self._buf, self._search = prompt, buf, None
        index, stash = len(self.history), ""
        cleared = None  # the text the last key, an Esc, cleared
        with term.raw():
            term.on_resume, term.erase_region = self._redraw, self._erase
            try:
                self._redraw()
                while True:
                    key = keys.read_key(term.fd_in, 0.05)
                    if key == "":
                        changed = self._print_task_lines()  # first: it takes the box away, so it is drawn again
                        if term.take_resized() or changed:
                            self._redraw()
                        continue
                    undo, cleared = cleared, None  # what Esc cleared can be had back only by an Esc right after
                    if self._search is not None and self._search_key(key):
                        pass
                    elif len(key) == 1 and key.isprintable():
                        buf.insert(key)
                    elif key == "alt-enter":
                        buf.insert("\n")
                    elif key.startswith("paste:"):
                        buf.insert(sanitize(key[6:], newlines=True))  # one edit; a paste never submits
                    elif key == "enter" and buf.text.endswith("\\"):
                        buf.set(buf.text[:-1] + "\n")  # a trailing backslash continues the line
                    elif key == "enter":
                        buf.cursor = len(buf.text)
                        self._finish("")
                        text = buf.text
                        if text.strip() and (not self.history or self.history[-1] != text):
                            self.history.append(text)
                        return text
                    elif key == "ctrl-c":
                        buf.end()
                        self._finish("^C")
                        raise KeyboardInterrupt
                    elif key == "eof" or (key == "ctrl-d" and not buf.text):
                        raise EOFError
                    elif key in ("up", "down"):
                        if (buf.up() if key == "up" else buf.down()):
                            pass  # inside a multi-line text the keys move between its lines
                        elif key == "up" and index > 0:
                            if index == len(self.history):
                                stash = buf.text
                            index -= 1
                            buf.set(self.history[index])
                        elif key == "down" and index < len(self.history):
                            index += 1
                            buf.set(self.history[index] if index < len(self.history) else stash)
                    elif key == "esc":  # clears the line; Esc again on the empty line brings it back
                        if buf.text:
                            cleared = buf.text
                            buf.set("")
                        elif undo:
                            buf.set(undo)
                        index = len(self.history)
                    elif key == "ctrl-r":
                        self._search = _Search(buf.text, buf.cursor)
                    elif key == "tab":
                        self._tab()
                    elif key == "ctrl-l":
                        if self.dock is not None:
                            self.dock.clear_screen()
                        else:
                            term.write("\x1b[H\x1b[2J")
                    elif key == "ctrl-z":
                        term.suspend()
                    else:
                        self._edit(key)
                    if term.take_resized() or not keys.pending(term.fd_in):
                        self._redraw()
            finally:
                if self.dock is not None:
                    self.dock.hide()  # whatever the way out, the box does not stay on screen
                term.on_resume = term.erase_region = None

    def _finish(self, mark: str) -> None:
        """The line is done (Enter or Ctrl-C): with the box it is echoed into scrollback and the box goes."""
        if self._boxed():
            first, *rest = self._buf.text.split("\n")
            self.dock.print_above("\n".join([f"> {first}", *(f"  {r}" for r in rest)]) + f"{mark}\n")
        else:
            self._redraw()
            self.term.write(mark + ("\r\n" if not mark else ""))

    def _find(self, start: int) -> int:
        """The newest history entry at or before index `start` that holds the query; -1 when none does."""
        q = self._search.query
        return next((i for i in range(min(start, len(self.history) - 1), -1, -1) if q in self.history[i]), -1)

    def _search_key(self, key: str) -> bool:
        """Handle `key` during Ctrl-R; False when it ends the search and is then to be handled as usual. Enter keeps
        the match on the line for editing (it does not run it); Esc and Ctrl-G give back the line from before."""
        s, buf = self._search, self._buf
        if key == "ctrl-r" or (len(key) == 1 and key.isprintable()) or key == "backspace":
            if key == "backspace":
                s.query = s.query[:-1]
                found = self._find(len(self.history) - 1) if s.query else -1
            elif key == "ctrl-r":
                found = self._find((s.hit if s.hit >= 0 else len(self.history)) - 1) if s.query else -1
            else:
                s.query += key
                found = self._find(s.hit if s.hit >= 0 else len(self.history) - 1)
            s.failed = found < 0 and bool(s.query)
            if found >= 0 or not s.query:
                s.hit = found
            if s.hit >= 0 and s.query:
                buf.set(self.history[s.hit])
            elif not s.query:
                buf.text, buf.cursor = s.text, s.cursor
            return True
        self._search = None
        if key in ("esc", "ctrl-g", "ctrl-c"):
            buf.text, buf.cursor = s.text, s.cursor
            return key != "ctrl-c"
        return key == "enter"

    def _edit(self, key: str) -> None:
        buf = self._buf
        action = {"left": buf.left, "right": buf.right, "home": buf.home, "ctrl-a": buf.home, "end": buf.end,
                  "ctrl-e": buf.end, "backspace": buf.backspace, "delete": buf.delete, "ctrl-d": buf.delete,
                  "ctrl-k": buf.kill_end, "ctrl-u": buf.kill_start, "ctrl-w": buf.kill_word,
                  "ctrl-b": buf.left, "ctrl-f": buf.right}.get(key)
        if action is not None:
            action()

    def _tab(self) -> None:
        buf = self._buf
        before = buf.text[:buf.cursor]
        word = before[before.rfind(" ") + 1:]
        matches = [sanitize(m) for m in self.complete(before, word)]  # the candidates come from manifests
        if not matches:
            return
        common = _common_prefix(matches)
        if len(matches) == 1:
            insert = matches[0] + " "
        elif len(common) > len(word):
            insert = common
        else:
            rows = _columns(matches, self.term.size()[0])
            if self._boxed():
                self.dock.print_above("\n".join(rows) + "\n")
            else:
                self.term.write("\r\n" + "\r\n".join(rows) + "\r\n")
            return
        start = buf.cursor - len(word)
        buf.text = buf.text[:start] + insert + buf.text[buf.cursor:]
        buf.cursor = start + len(insert)
