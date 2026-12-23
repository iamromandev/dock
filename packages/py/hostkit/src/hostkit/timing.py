"""When a schedule is due: parse the timing flags, describe a timing and find the next time.

No clock and no files here: every time is passed in.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, tzinfo

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
FLAGS = ("--at", "--daily", "--weekly", "--every")
UNITS = {"d": 86400, "h": 3600, "m": 60}  # largest first: describe uses the first that divides
MIN_EVERY = 5 * 60
MAX_EVERY = 30 * 86400
USAGE = "give one of --at HH:MM, --daily HH:MM, --weekly DAYS HH:MM or --every N{m,h,d}"


@dataclass(frozen=True)
class Timing:
    kind: str  # "at" | "daily" | "weekly" | "every"
    minute: int | None = None  # minutes after midnight (at, daily, weekly)
    days: tuple[int, ...] = ()  # 0 = Monday (weekly)
    seconds: int | None = None  # every


def _minute(text: str) -> int:
    m = re.fullmatch(r"([0-9]{2}):([0-9]{2})", text)
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        raise ValueError(f"not a time (HH:MM): {text}")
    return int(m[1]) * 60 + int(m[2])


def _days(text: str) -> tuple[int, ...]:
    names = text.split(",")
    if not all(n in DAYS for n in names):
        raise ValueError(f"not a list of days ({','.join(DAYS)}): {text}")
    return tuple(sorted({DAYS.index(n) for n in names}))


def _seconds(text: str) -> int:
    m = re.fullmatch(r"([0-9]{1,9})([mhd])", text)
    seconds = int(m[1]) * UNITS[m[2]] if m else 0
    if not MIN_EVERY <= seconds <= MAX_EVERY:
        raise ValueError(f"not an interval from 5m to 30d: {text}")
    return seconds


def parse(args: list[str]) -> tuple[Timing, list[str]]:
    """The timing args start with and the words after it; ValueError when there is not exactly one."""
    if not args or args[0] not in FLAGS:
        raise ValueError(USAGE)
    flag = args[0]
    count = 2 if flag == "--weekly" else 1
    values, rest = args[1 : 1 + count], args[1 + count :]
    if len(values) < count or (rest and rest[0] in FLAGS):
        raise ValueError(USAGE)
    kind = flag[2:]
    if kind == "every":
        return Timing(kind, seconds=_seconds(values[0])), rest
    days = _days(values[0]) if kind == "weekly" else ()
    return Timing(kind, minute=_minute(values[-1]), days=days), rest


def describe(t: Timing) -> str:
    if t.kind == "every":
        unit, size = next((u, s) for u, s in UNITS.items() if t.seconds % s == 0)
        return f"every {t.seconds // size}{unit}"
    clock = f"{t.minute // 60:02d}:{t.minute % 60:02d}"
    if t.kind == "weekly":
        return f"weekly {','.join(DAYS[d] for d in t.days)} {clock}"
    return f"{t.kind} {clock}"


def _timestamp(day: date, minute: int, tz: tzinfo | None) -> float:
    """That local time on that day. A repeated time is its first one (fold=0); one that daylight saving skips is the
    first valid minute after it."""
    wall = datetime(day.year, day.month, day.day, minute // 60, minute % 60)
    while True:
        stamp = wall.replace(tzinfo=tz).timestamp()
        if datetime.fromtimestamp(stamp, tz).replace(tzinfo=None) == wall:
            return stamp
        wall += timedelta(minutes=1)


def next_after(t: Timing, since: float, created: float, tz: tzinfo | None = None) -> float:
    """The first due time strictly after `since`. `every` counts elapsed seconds from `created`; the others read the
    clock of `tz` (None: the system's local zone)."""
    if t.kind == "every":
        k = max(1, math.floor((since - created) / t.seconds) + 1)
        while created + k * t.seconds <= since:
            k += 1
        return created + k * t.seconds
    day = datetime.fromtimestamp(since, tz).date() - timedelta(days=1)
    while True:
        if t.kind != "weekly" or day.weekday() in t.days:
            stamp = _timestamp(day, t.minute, tz)
            if stamp > since:
                return stamp
        day += timedelta(days=1)
