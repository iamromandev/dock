"""The files that a plugin's rows name, for a client to open. A plugin's rows are untrusted: only an existing regular
file inside one of the run's folders, after following links, is confirmed."""

from __future__ import annotations

import os
import stat
from collections.abc import Callable

from hostkit.appspec import opens

MAX_NAME = 4096  # characters


def access(manifest, picked, dirs) -> Callable[[str], dict]:
    """What the RemoteUI of a plugin needs to confirm files in a run of `manifest`: for that plugin the columns its
    screen opens, and the folders its permissions let it read, the in folder first. Nothing for another plugin of the
    run, or when the client picked files: the folders are not what the plugin was given then.

    Call it once, before the run: the folders are resolved here and never again, so that a plugin that swaps a parent
    of one for a link gets nothing from where the link leads."""
    roots = []
    if "fs:read:in" in manifest.permissions:
        roots.append(dirs.in_dir or dirs.out_dir)  # without an in folder of its own, the out folder is read
    if "fs:write:cwd" in manifest.permissions and dirs.out_dir not in roots:
        roots.append(dirs.out_dir)
    granted = {} if picked else {"opens": opens(manifest.app), "roots": [os.path.realpath(r) for r in roots]}
    return lambda plugin: granted if plugin == manifest.id else {}


def confirm(names: list[str], roots: list[str]) -> list[str | None]:
    """For each name, the real path of the file it names inside the first of `roots` that has it, else None. A
    relative name is looked up in each root; an absolute one must pass the same check. Never raises.
    `roots`: real paths, as access() resolved them."""
    return [_confirm(name, roots) for name in names]


def _confirm(name: str, roots: list[str]) -> str | None:
    # a length limit before any path work: realpath takes quadratic time, and a cancel can not interrupt it
    if not name or len(name) > MAX_NAME or "\0" in name:
        return None
    for root in roots:
        try:
            path = os.path.realpath(os.path.join(root, name))
            path.encode()  # raises for a name that cannot go on the wire
            if stat.S_ISREG(os.stat(path).st_mode) and os.path.commonpath([root, path]) == root:
                return path
        except (OSError, ValueError, RecursionError):
            continue
    return None
