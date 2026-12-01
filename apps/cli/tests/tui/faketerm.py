"""A fake terminal that interprets dock's own sequences into a screen, so tests can look at what a user would see."""

import math
import re
import threading

from src.terminal.textwidth import width

_SEQ = re.compile(r"\x1b\[([0-9;?]*)([A-Za-z])")


class FakeTerm:
    def __init__(self, cols=80, rows=24, cursor_to_line_end=False):
        # macOS Terminal keeps the cursor at the end of the reflowed line it was on, not at its own offset
        self.cursor_to_line_end = cursor_to_line_end
        self.cols, self.rows = cols, rows
        self.lock = threading.RLock()
        self.lines = [""]       # every row ever written, scrollback included (reflowed on resize)
        self.row, self.col = 0, 0
        self.writes = []
        self.resized = False

    def size(self):
        return self.cols, self.rows

    def take_resized(self):
        was, self.resized = self.resized, False
        return was

    def resize(self, cols, rows=None):
        """Reflow like a terminal does: a row longer than the new width becomes several rows."""
        out, new_row, new_col = [], 0, 0
        for i, line in enumerate(self.lines):
            n = max(1, math.ceil(width(line) / cols)) if cols < self.cols else 1
            if i == self.row:
                new_row, new_col = len(out) + self.col // cols, self.col % cols
                if self.cursor_to_line_end and cols < self.cols:
                    new_row, new_col = len(out) + n - 1, self.col % cols
            out.extend(_chunks(line, cols) if cols < self.cols else [line])
        self.lines, self.row, self.col = out or [""], new_row, new_col
        self.cols, self.rows = cols, rows or self.rows
        self.resized = True

    def write(self, s):
        self.writes.append(s)
        pos = 0
        while pos < len(s):
            m = _SEQ.match(s, pos)
            if m:
                self._csi(m.group(1), m.group(2))
                pos = m.end()
                continue
            c = s[pos]
            pos += 1
            if c == "\r":
                self.col = 0
            elif c == "\n":
                self.row += 1
                while len(self.lines) <= self.row:
                    self.lines.append("")
            else:
                line = self.lines[self.row].ljust(self.col)
                self.lines[self.row] = line[:self.col] + c + line[self.col + 1:]
                self.col += 1

    def _csi(self, arg, cmd):
        n = int(arg) if arg.isdigit() else 1
        if cmd == "A":
            self.row = max(0, self.row - n)
        elif cmd == "B":
            self.row += n
            while len(self.lines) <= self.row:
                self.lines.append("")
        elif cmd == "C":
            self.col += n
        elif cmd == "K":
            self.lines[self.row] = self.lines[self.row][:self.col]
        elif cmd == "J" and arg in ("", "0"):
            self.lines[self.row] = self.lines[self.row][:self.col]
            del self.lines[self.row + 1:]
        elif cmd == "J" and arg == "2":
            self.lines, self.row, self.col = [""], 0, 0
        elif cmd == "H":
            self.row = self.col = 0

    def screen(self):
        return [line.rstrip() for line in self.lines]


def _chunks(line, cols):
    out, cur, used = [], "", 0
    for c in line:
        w = width(c)
        if used + w > cols:
            out.append(cur)
            cur, used = "", 0
        cur += c
        used += w
    return [*out, cur]
