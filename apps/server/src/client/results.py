"""The files a run made, as `done` lists them. A plugin's outputs are untrusted: only files in the out folder pass."""

from __future__ import annotations

import logging
import os
import stat
import unicodedata
from pathlib import Path

log = logging.getLogger("dock.server")

MAX_FILES = 100


def result_files(outputs: object, out_dir: Path) -> tuple[list[dict], bool]:
    """`{path, size}` of `outputs["file"]` and then `outputs["files"]`, and whether there were more than MAX_FILES.

    Only an existing regular file inside `out_dir`, after following links, is listed, and each one once.
    """
    if not isinstance(outputs, dict):
        return [], False
    one, several = outputs.get("file"), outputs.get("files")
    names = [n for n in [one, *(several if isinstance(several, list) else [])] if isinstance(n, str)]
    root = os.path.realpath(out_dir)
    found: dict[str, int] = {}  # real path -> size, in the order of the names
    seen: set[tuple] = set()
    skipped, more = 0, False
    for name in names:
        try:
            path = os.path.realpath(os.path.join(root, name))
            path.encode()  # raises for a name that cannot go on the wire
            info = os.stat(path)
        except (OSError, ValueError):
            skipped += 1
            continue
        if not stat.S_ISREG(info.st_mode) or os.path.commonpath([root, path]) != root:
            skipped += 1
            continue
        # one file under two spellings, on a disk that ignores case, is one result; hard links with other names are not
        key = (info.st_dev, info.st_ino, unicodedata.normalize("NFC", path).casefold())
        if key in seen:
            continue
        if len(found) == MAX_FILES:
            more = True
            break
        seen.add(key)
        found[path] = info.st_size
    if skipped:
        log.warning("left out %d result file(s): not a file inside the out folder", skipped)
    return [{"path": p, "size": s} for p, s in found.items()], more
