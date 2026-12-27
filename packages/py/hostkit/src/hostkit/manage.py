"""What the catalog offers next to what is installed, and what one of those plugins asks for. Nothing is written.

The server is the only caller; the CLI has its own wording of the same rules.
"""

from __future__ import annotations

import shlex
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from hostkit import approve, catalog
from hostkit.broker import LLM_ID
from hostkit.manifest import Manifest, ManifestError


@dataclass(frozen=True)
class Program:
    """A plugin's own program as the user reads and approves it."""

    command: str
    port: int


@dataclass(frozen=True)
class Offer:
    manifest: Manifest
    folder: Path
    several: bool  # more than one catalog folder holds the id: `dock plugin install <id>` refuses it


@dataclass(frozen=True)
class Shelf:
    missing: list[Offer]  # not installed, sorted by id
    updates: dict[str, Offer]  # installed, with a newer version in the catalog


def shelf(store, warn: Callable[[str], None]) -> Shelf:
    """The catalog read once: the highest version of each plugin that is not installed, and the newer versions of
    those that are. A wrong [catalog] table is one warning and an empty shelf."""
    try:
        available = catalog.load(store, warn)
    except ManifestError as e:
        warn(str(e))
        return Shelf([], {})

    folders: dict[str, int] = {}
    usable: dict[str, list[tuple[tuple[int, ...], catalog.Available]]] = {}
    for a in available:
        m = a.manifest
        folders[m.id] = folders.get(m.id, 0) + 1  # also the copies that are left out: install by id counts them
        version = catalog.parse_version(m.version)
        shown = program(m)
        if version is None:
            warn(f"catalog plugin {a.folder} skipped: version '{m.version}' is not dotted numbers")
        elif shown is not None and not shown.command.isprintable():  # what is read must be what is approved
            warn(f"catalog plugin {a.folder} skipped: its [server] command is not printable")
        else:
            usable.setdefault(m.id, []).append((version, a))

    def offer(plugin_id: str) -> Offer:
        top = max(v for v, _ in usable[plugin_id])
        best = min((a for v, a in usable[plugin_id] if v == top), key=lambda a: str(a.folder))
        return Offer(best.manifest, best.folder, folders[plugin_id] > 1)

    index = store.index()
    good = [a for copies in usable.values() for _, a in copies]
    # a tie of the highest version is an error for `plugin update`, but still a newer version: it has `new`
    updates = {c.plugin_id: offer(c.plugin_id) for c in catalog.compare(store, [], good, warn) if c.new}
    return Shelf([offer(pid) for pid in sorted(usable) if pid not in index], updates)


def program(m: Manifest) -> Program | None:
    if m.server is None:
        return None
    return Program(shlex.join([m.server.cmd, *m.server.args]), m.server.port)


def asks(new: Manifest, old: Manifest | None, store) -> list[str]:
    """The grants (`perm:…`, `env:…`) of `new` that `old` lacks; all of them when `old` is None.

    The own program is never one of them: it takes its own yes, see approve.server_added."""
    held = set() if old is None else set(approve.keys(old))
    return [key for key in approve.keys(new) if key not in held and not key.startswith("server:")]


def needs(m: Manifest) -> list[str]:
    """The ids of the other plugins that a run of `m` starts."""
    used = list(m.uses_servers)
    if "llm" in m.permissions and m.id != LLM_ID and LLM_ID not in used:
        used.append(LLM_ID)
    return used
