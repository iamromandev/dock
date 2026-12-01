"""Favorite stations (a JSON file under ~/.config/dock) and the last search (memory only)."""

import json
import os
import sys
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path

MAX_FAVORITES = 200
MAX_LAST = 20

_lock = threading.Lock()
_last = []


class Conflict(Exception):
    """A favorite with that name exists."""


class Full(Exception):
    """A list is at its size limit."""


class NotFound(Exception):
    """No favorite with that name."""


def _path():
    return Path.home() / ".config" / "dock" / "radio.json"


def _valid(data):
    return isinstance(data, list) and all(
        isinstance(e, dict) and isinstance(e.get("name"), str) and isinstance(e.get("station"), dict) for e in data
    )


def _quarantine(path):
    """Move a damaged file aside under a name that does not exist yet. Returns the new path."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    bad = path.with_name(f"{path.name}.bad-{stamp}")
    n = 0
    while bad.exists():
        n += 1
        bad = path.with_name(f"{path.name}.bad-{stamp}-{n}")
    os.replace(path, bad)
    return bad


def _load():
    path = _path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except ValueError:  # bad JSON or bad UTF-8; other read errors (OSError) say nothing about the content
        data = None
    if _valid(data):
        return data
    bad = _quarantine(path)
    print(f"radio: {path} was damaged; moved to {bad} and started an empty list", file=sys.stderr)
    _save([])
    return []


def _save(data):
    path = _path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".radio-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    dir_fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def favorites():
    with _lock:
        return _load()


def add(name, station):
    with _lock:
        data = _load()
        if any(e["name"] == name for e in data):
            raise Conflict(name)
        if len(data) >= MAX_FAVORITES:
            raise Full(MAX_FAVORITES)
        _save([*data, {"name": name, "station": station}])


def remove(name):
    with _lock:
        data = _load()
        kept = [e for e in data if e["name"] != name]
        if len(kept) == len(data):
            raise NotFound(name)
        _save(kept)


def set_last(stations):
    global _last
    if len(stations) > MAX_LAST:
        raise Full(MAX_LAST)
    with _lock:
        _last = list(stations)


def last():
    with _lock:
        return list(_last)
