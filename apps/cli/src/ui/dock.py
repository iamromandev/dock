"""The inline TUI's bottom: a bordered input box and a one-line status bar, drawn under all output.

Output scrolls above the box (`print_above`) and stays in scrollback; the box is erased when it is hidden. Every
text drawn here is sanitised, and the terminal only receives dock's own sequences: `\\r`, `ESC[nA`, `ESC[nB`, `ESC[nC`,
`ESC[J`, `ESC[H`, `ESC[2J`, and `ESC[2m` / `ESC[0m` around the status bar.

Unlike `LiveRegion` the cursor is left on the input row, not on the last row, so the next draw climbs
`_crow` rows (not `height - 1`) to the top of the block.
"""

from __future__ import annotations

import math
import os
import re
from collections.abc import Callable

from hostkit.uimsg import sanitize

from src.terminal.editor import LineBuffer, render
from src.terminal.term import LOCK_WAIT
from src.terminal.textwidth import cut, width

DIM, RESET = "\x1b[2m", "\x1b[0m"
HINT = "/help"
MAX_INPUT_ROWS = 10  # input rows the box shows before it scrolls
_SGR = re.compile(r"\x1b\[[0-9;]*m")


def short_cwd(cwd: str) -> str:
    home = os.path.expanduser("~")
    if home and home != "/" and (cwd == home or cwd.startswith(home + os.sep)):
        return "~" + cwd[len(home):]
    return cwd


def status_line(cwd: str, state: str, hint: str, cols: int) -> str:
    """`cwd · state · hint` cut to `cols` columns, dim unless NO_COLOR."""
    text = cut(" · ".join(sanitize(p) for p in (cwd, state, hint)), cols)
    return text if os.environ.get("NO_COLOR") else f"{DIM}{text}{RESET}"


def box_lines(prompt: str, buf_lines: list[str], cols: int, cursor: int | None = None, row: int | None = None,
              max_rows: int = MAX_INPUT_ROWS) -> tuple[list[str], tuple[int, int]]:
    """The box as rows, each exactly `cols` wide, and the cursor's (row, column). `cursor` counts code points in
    line `row` (default: the last, at its end). More than `max_rows` lines show a window of `max_rows` lines
    that ends at the cursor's line (the first `max_rows` lines while the cursor is among them)."""
    inner = max(1, cols - 4)
    lines = [sanitize(t) for t in buf_lines] or [""]
    row = len(lines) - 1 if row is None else max(0, min(row, len(lines) - 1))
    first = 0
    if len(lines) > max_rows:
        first = max(0, min(row - max_rows + 1, len(lines) - max_rows))
    rows: list[str] = ["╭" + "─" * (cols - 2) + "╮"]
    crow, ccol = 1, 2
    for i in range(first, min(len(lines), first + max_rows)):
        buf = LineBuffer()
        buf.insert(lines[i])
        if i == row and cursor is not None:
            buf.cursor = max(0, min(cursor, len(lines[i])))
        shown, col = render(prompt if i == 0 else " " * width(prompt), buf, inner + 1)
        rows.append("│ " + shown + " " * (inner - width(shown)) + " │")
        if i == row:
            crow, ccol = len(rows) - 1, 2 + col
    rows.append("╰" + "─" * (cols - 2) + "╯")
    return rows, (crow, ccol)


class Dock:
    MIN_COLS, MIN_ROWS = 20, 5
    BLOCK_ROWS = 4  # the box (3) and the status bar

    def __init__(self, term, cwd: Callable[[], str] = os.getcwd, tasks=None):
        self.term = term
        self._cwd = cwd
        self.tasks = tasks            # a src.ui.tasks.Tasks: its areas are drawn above the box, its status in the bar
        self.state = "idle"
        self._drawn: list[str] = []   # the rows on screen
        self._crow = self._ccol = 0   # where the cursor is within them
        self._drawn_cols = 0

    def fits(self) -> bool:
        cols, rows = self.term.size()
        return cols >= self.MIN_COLS and rows >= self.MIN_ROWS

    def _clear(self) -> str:
        """The sequence that erases the block, from the cursor up to its first row."""
        if not self._drawn:
            return ""
        now = self.term.size()[0]
        up = self._crow
        if now < self._drawn_cols:  # the terminal reflowed the rows it drew
            def rows_of(r: str) -> int:
                return max(1, math.ceil(width(_SGR.sub("", r)) / now))

            # Terminals disagree on where the cursor lands in its reflowed row: macOS Terminal puts it on the
            # last piece, iTerm2 on the piece holding its column. Climb for the farther one, so no row of the
            # old box is left behind (a stray border is worse than the one blank row this may erase).
            up = sum(rows_of(r) for r in self._drawn[:self._crow]) + rows_of(self._drawn[self._crow]) - 1
        return "\r" + (f"\x1b[{up}A" if up else "") + "\x1b[J"

    def dirty(self) -> bool:
        """Did a background task change something the block shows (or the lines to print above it)?"""
        return self.tasks is not None and self.tasks.dirty()

    def refresh_tasks(self) -> None:
        """Print what the tasks finished above the block; the caller draws the block again."""
        lines = self.tasks.take_lines() if self.tasks is not None else []
        if lines:
            self.print_above("\n".join(lines) + "\n")

    def _status(self, cols: int) -> str:
        state = " · ".join(p for p in (self.state, self.tasks.status() if self.tasks is not None else "") if p)
        return status_line(short_cwd(self._cwd()), state, HINT, cols)

    def draw(self, prompt: str, buf_lines: list[str], cursor: int, row: int | None = None) -> None:
        with self.term.lock:
            cols, rows = self.term.size()
            box, (crow, ccol) = box_lines(prompt, buf_lines, cols, cursor, row, max(1, min(MAX_INPUT_ROWS, rows - 4)))
            room = min(rows // 3, rows - len(box) - 1)  # the tasks' areas get a third of the screen at most
            above = self.tasks.area_lines(cols, room) if self.tasks is not None else []
            crow += len(above)
            frame = [*above, *box, self._status(cols)]
            up = len(frame) - 1 - crow
            out = (self._clear() or "\r") + "\r\n".join(frame)
            out += (f"\x1b[{up}A" if up else "") + "\r" + (f"\x1b[{ccol}C" if ccol else "")
            self.term.write(out)
            self._drawn, self._crow, self._ccol, self._drawn_cols = frame, crow, ccol, cols

    def footer(self) -> str:
        """The status bar alone, for the live area's last line while a plugin runs ("" when the box does not fit)."""
        if not self.fits():
            return ""
        return self._status(self.term.size()[0])

    def print_above(self, text: str) -> None:
        """Write `text` where the box starts; the box is drawn again by the next draw."""
        with self.term.lock:
            clean = sanitize(text, newlines=True)
            if clean and not clean.endswith("\n"):
                clean += "\n"  # the next draw starts on this row otherwise
            out = self._clear() + clean.replace("\n", "\r\n")
            self.term.write(out)
            self._drawn = []

    def hide(self) -> None:
        """Erase the block. Also called from a signal handler, so the lock is waited for a short time only."""
        got = self.term.lock.acquire(timeout=LOCK_WAIT)
        try:
            out = self._clear()
            if out:
                self.term.write(out)
                self._drawn = []
        finally:
            if got:
                self.term.lock.release()

    def clear_screen(self) -> None:
        """Clear the screen and leave the cursor where the next box starts: the last rows."""
        with self.term.lock:
            down = self.term.size()[1] - self.BLOCK_ROWS if self.fits() else 0
            self.term.write("\x1b[H\x1b[2J" + (f"\x1b[{down}B" if down > 0 else ""))
            self._drawn = []
