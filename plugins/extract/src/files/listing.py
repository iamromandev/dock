"""--list: one table of what an unpack would do; nothing is written and no password is asked."""

import fnmatch
import os

from plugkit import ui
from plugkit.cancel import Failure, stop_if_cancelled
from text.names import MAX_NAME, check_name
from work.checker import Checker

from .readers import build_reader, guarded

MAX_ROWS = 1000  # rows in the --list table


def matcher(patterns):
    """Whether a normalised name is kept: every name when there are no patterns, else any glob matches."""
    if not patterns:
        return lambda name: True
    return lambda name: any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def human(n):
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def list_archive(fh, kind, comp, archive, limits, patterns):
    """One table of the entries (the matching ones with --only); nothing is written and no password is asked."""
    size = os.fstat(fh.fileno()).st_size
    fh.seek(0)
    keep, checker, rows, total = matcher(patterns), Checker(limits), [], 0
    reader = build_reader(kind, fh, comp, archive, size, limits)
    try:
        for entry in guarded(reader.entries()):
            stop_if_cancelled()
            checker.tick()
            try:
                name = check_name(entry.name)
            except Failure as e:
                name, note = entry.name, f"refused: {e}"
            else:
                note = ""
            if name == "" and entry.kind == "dir":
                continue  # the archive root
            wanted = keep(name)
            try:
                if not note:
                    checker.check(entry, wanted)
            except Failure as e:
                note = f"refused: {e}"
            if not wanted:
                continue
            total += 1
            if len(rows) < MAX_ROWS:
                kind_name = {"dir": "dir", "symlink": "link", "hardlink": "link"}.get(entry.kind, "file")
                rows.append([name[:MAX_NAME], "" if entry.size is None else entry.size, kind_name,
                             note or ("encrypted" if entry.encrypted else "")])
    finally:
        reader.close()
    if patterns and not total:
        raise Failure("no entry matches --only")
    ui.table("entries", archive, ["name", "size", "type", "note"], rows)
    if total > len(rows):
        ui.say("info", f"… {total - len(rows)} more entries not shown")
    return {"entries": total}
