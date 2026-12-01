"""Keys from a terminal: bytes in, names out.

`read_key` reads one byte at a time with os.read, so what select() reports is what is left unread (the editor
uses that to read a whole paste before it redraws once). A paste is read in chunks; what follows its end marker
in the chunk is kept and read first by the next call.

Names: a typed character is itself ("a", "é", " "). Others: "enter", "backspace", "delete", "tab", "left",
"right", "up", "down", "home", "end", "esc", "alt-enter", "ctrl-a" .. "ctrl-z", and "eof" at the end of the
input. A bracketed paste is one key, "paste:" and its text (at most 64 KB; controls dropped except "\\n", tab as a
space). Anything else (other Alt combinations, function keys, bad UTF-8) is dropped.
"""

from __future__ import annotations

import os
import select
import time

ESC_WAIT = 0.15  # seconds to wait for the rest of a sequence after ESC (a slow link splits sequences); a bare Esc takes this long
_CSI_FINAL = {"A": "up", "B": "down", "C": "right", "D": "left", "H": "home", "F": "end"}
_CSI_TILDE = {"1": "home", "7": "home", "4": "end", "8": "end", "3": "delete"}
PASTE_MAX = 65536  # bytes of a paste that are kept
PASTE_WAIT = 5.0   # seconds a paste may stall before read_key gives up for now; the paste is still not over
PASTE_CHUNK = 4096
_PASTE_END = b"\x1b[201~"
_CONTROL = {0x09: "tab", 0x0A: "enter", 0x0D: "enter", 0x08: "backspace", 0x7F: "backspace"}


def _ready(fd: int, timeout: float | None) -> bool:
    return bool(select.select([fd], [], [], timeout)[0])


_pushback: dict[int, bytearray] = {}  # fd -> bytes read after a paste's end marker, not yet taken
_pasting: dict[int, list] = {}        # fd -> [text kept, last bytes seen] of a paste whose end has not come


def _byte(fd: int, timeout: float | None) -> bytes | None:
    """One byte; None when none came within `timeout`, b"" at the end of the input."""
    left = _pushback.get(fd)
    if left:
        b = bytes(left[:1])
        del left[:1]
        if not left:
            del _pushback[fd]
        return b
    if not _ready(fd, timeout):
        return None
    return os.read(fd, 1)


def _chunk(fd: int, timeout: float | None) -> bytes | None:
    """Up to PASTE_CHUNK bytes; None when none came within `timeout`, b"" at the end of the input."""
    left = _pushback.pop(fd, None)
    if left:
        return bytes(left)
    if not _ready(fd, timeout):
        return None
    return os.read(fd, PASTE_CHUNK)


def pending(fd: int) -> bool:
    """Is a key already waiting to be read?"""
    return bool(_pushback.get(fd)) or _ready(fd, 0)


def _paste(fd: int, stall: float | None, resumed: bool = False) -> str | None:
    """Read a paste (ESC[200~ is read) up to ESC[201~ and give the key "paste:..." ("" when it is empty). None when
    nothing came for `stall` seconds: the paste is still on, and the next call goes on with it (`resumed`). In a
    resumed paste a Ctrl-C byte is the user giving up on an end marker that never came: the paste is dropped and
    the key is "ctrl-c" (a terminal strips controls from what it pastes, so it is not part of the paste)."""
    state = _pasting.setdefault(fd, [bytearray(), b""])
    kept, tail = state
    while True:
        chunk = _chunk(fd, stall)
        if chunk is None:
            return None
        if resumed and b"\x03" in chunk:
            rest = chunk[chunk.index(b"\x03") + 1:]
            if rest:
                _pushback[fd] = bytearray(rest)
            del _pasting[fd]
            return "ctrl-c"
        window = tail + chunk
        i = window.find(_PASTE_END)
        if i >= 0 or not chunk:  # the end marker, or the input ended
            done = window[:i] if i >= 0 else window
            if i >= 0 and window[i + len(_PASTE_END):]:
                _pushback[fd] = bytearray(window[i + len(_PASTE_END):])
            break
        cut = max(0, len(window) - len(_PASTE_END) + 1)  # the end marker may start in what is last
        kept += window[:cut][:max(0, PASTE_MAX - len(kept))]  # past the cap nothing is kept, but the end is awaited
        tail = state[1] = window[cut:]
    del _pasting[fd]
    kept += done[:max(0, PASTE_MAX - len(kept))]
    text = bytes(kept).decode("utf-8", "ignore").replace("\r\n", "\n").replace("\r", "\n").replace("\t", " ")
    text = "".join(c for c in text if c == "\n" or c.isprintable() or ord(c) > 0x9F)
    return "paste:" + text if text else ""


def _sequence(fd: int) -> str:
    """The key of an escape sequence (the ESC is read); "" when it is unknown or ends early."""
    first = _byte(fd, ESC_WAIT)
    if first is None:
        return "esc"
    if first == b"[":
        params = b""
        while True:
            b = _byte(fd, ESC_WAIT)
            if not b:
                return ""
            if 0x40 <= b[0] <= 0x7E:  # the final byte
                break
            params += b
        final, number = b.decode("latin-1"), params.decode("latin-1").split(";")[0]
        if final == "~":
            if number == "200":
                return _paste(fd, PASTE_WAIT) or ""
            return _CSI_TILDE.get(number, "")
        return _CSI_FINAL.get(final, "") if not params.startswith(b"?") else ""
    if first == b"O":
        b = _byte(fd, ESC_WAIT)
        return _CSI_FINAL.get(b.decode("latin-1"), "") if b else ""
    return "alt-enter" if first in (b"\r", b"\n") else ""  # other Alt+key: dropped


def read_key(fd: int, timeout: float | None = None) -> str:
    """The next key; "" when `timeout` seconds pass without one."""
    end = None if timeout is None else time.monotonic() + timeout
    while True:
        left = None if end is None else max(0.0, end - time.monotonic())
        if fd in _pasting:  # a paste that stalled earlier: what comes is still the paste, never keys
            key = _paste(fd, PASTE_WAIT if left is None else left, resumed=True)
            if key:
                return key
            if end is not None and time.monotonic() >= end:
                return ""
            continue
        b = _byte(fd, left)
        if b is None:
            return ""
        if not b:
            return "eof"
        code = b[0]
        key = ""
        if code == 0x1B:
            key = _sequence(fd)
        elif code in _CONTROL:
            key = _CONTROL[code]
        elif code < 0x20:
            key = f"ctrl-{chr(code + 0x60)}" if code else ""
        elif code >= 0x80:
            length = next((n for n, lo, hi in ((2, 0xC2, 0xDF), (3, 0xE0, 0xEF), (4, 0xF0, 0xF4)) if lo <= code <= hi), 0)
            rest = b"".join(_byte(fd, ESC_WAIT) or b"" for _ in range(length - 1))
            try:
                key = (b + rest).decode("utf-8") if length else ""
            except UnicodeDecodeError:
                key = ""
        else:
            key = chr(code)
        if key:
            return key
        if end is not None and time.monotonic() >= end:
            return ""
