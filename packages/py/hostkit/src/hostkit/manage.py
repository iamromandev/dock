"""What the catalog offers next to what is installed, and one checked change of the installed plugins.

A change names a plugin by its id and says what the user was shown; it is made only when that is still true. The
server is the only caller; the CLI has its own wording of the same rules.
"""

from __future__ import annotations

import shlex
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from hostkit import approve as approvals
from hostkit import catalog, hubpins
from hostkit.broker import LLM_ID
from hostkit.manifest import Manifest, ManifestError
from hostkit.store import staged


class Stale(ManifestError):
    """The plugin is not what the user was shown; nothing was changed."""


class Unknown(ManifestError):
    """The catalog, or the index, has no plugin with this id; nothing was changed."""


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
    ids: frozenset[str] = frozenset()  # every id with a usable copy in the catalog, also when it is installed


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
    return Shelf([offer(pid) for pid in sorted(usable) if pid not in index], updates, frozenset(usable))


def program(m: Manifest) -> Program | None:
    if m.server is None:
        return None
    return Program(shlex.join([m.server.cmd, *m.server.args]), m.server.port)


def asks(new: Manifest, old: Manifest | None, store) -> list[str]:
    """The grants (`perm:…`, `env:…`) of `new` that `old` lacks; all of them when `old` is None.

    The own program is never one of them: it takes its own yes, see approvals.server_added."""
    held = set() if old is None else set(approvals.keys(old))
    return [key for key in approvals.keys(new) if key not in held and not key.startswith("server:")]


def needs(m: Manifest) -> list[str]:
    """The ids of the other plugins that a run of `m` starts."""
    used = list(m.uses_servers)
    if "llm" in m.permissions and m.id != LLM_ID and LLM_ID not in used:
        used.append(LLM_ID)
    return used


def held(store, plugin_id: str) -> Manifest | None:
    """The installed plugin as far as it can still be read, for what it was granted; None when it cannot be. What an
    update adds is counted from this one, both when it is shown and when it is asked for."""
    try:
        return store.get(plugin_id, any_api=True)
    except (ManifestError, OSError, KeyError):
        return None


def install(
    store,
    plugin_id: str,
    version: str,
    grants: list[str],
    allowed: Program | None,
    warn: Callable[[str], None],
) -> tuple[str | None, Manifest]:
    """Install or update a catalog plugin; returns the version it replaced and the installed manifest.

    `version`, `grants` (see `asks`) and `allowed`, the own program the user said yes to, are what was shown. They are
    compared with the private copy that is then installed, and not with what the catalog said before: it may have
    changed since. Without `allowed` the program gets no approval, but one that holds for the same command is kept."""
    offers = shelf(store, warn)
    offer = offers.updates.get(plugin_id) or next(
        (o for o in offers.missing if o.manifest.id == plugin_id), None
    )
    if offer is None:
        if plugin_id in store.index():
            raise Stale("the catalog has no newer version of this plugin")
        raise Unknown("the catalog has no plugin with this id")
    if offer.several:
        raise ManifestError(f"{plugin_id} is in several catalog folders; install it by its folder in a terminal")
    with staged(offer.folder) as copy, store.changing():
        new = Manifest.load(copy)
        store.settle(plugin_id)  # before `held` reads what is installed
        entry = store.index().get(plugin_id)
        old = held(store, plugin_id) if entry is not None else None
        shown = program(new)
        if (new.id, new.version) != (plugin_id, version) or not _newer(version, entry):
            raise Stale(f"{plugin_id} {version} is not what the catalog has now")
        if set(asks(new, old, store)) != set(grants):
            raise Stale(f"{plugin_id} {version} asks for something else than was shown")
        if shown is not None and not shown.command.isprintable():  # `shelf` leaves it out: it has changed since
            raise Stale(f"{plugin_id} {version} has an own program whose command is not printable")
        if allowed is not None and allowed != shown:
            raise Stale(f"the own program of {plugin_id} {version} is not the one that was shown")
        granted = new.server is not None and (
            allowed is not None or not approvals.server_added(new, old, store)
        )
        if entry is None:
            old_version, installed = None, store.install(copy, granted)
        else:
            old_version, installed = store.update(plugin_id, copy, granted)
    hubpins.refresh(store, warn=warn)  # as after an install in a terminal; never raises
    return old_version, installed


@dataclass(frozen=True)
class Removed:
    """What was removed, read while it was still there."""

    version: str
    manifest: Manifest | None  # None: it could not be read any more
    allowed: bool  # its own program was approved


def remove(store, plugin_id: str, warn: Callable[[str], None]) -> Removed:
    """Remove an installed plugin, also one that no longer loads, as `dock plugin remove` does."""
    with store.changing():
        store.settle(plugin_id)  # before `held` reads what is installed
        entry = store.index().get(plugin_id)
        if entry is None:
            raise Unknown("no plugin with this id is installed")
        old = held(store, plugin_id)
        removed = Removed(entry["version"], old, old is not None and store.server_granted(old))
        store.remove(plugin_id)
    hubpins.refresh(store, warn=warn)  # as after a removal in a terminal; never raises
    return removed


def _newer(version: str, entry: dict | None) -> bool:
    """Whether `version` may be installed over the index entry `entry` (None: it is not installed)."""
    new = catalog.parse_version(version)
    if new is None or entry is None:
        return new is not None
    old = catalog.parse_version(entry["version"])
    return old is not None and new > old


def approve(store, plugin_id: str, allowed: Program) -> Manifest:
    """Approve the own program of an installed plugin when it is the one that was shown; nothing is reinstalled."""
    with store.changing():
        if plugin_id not in store.index():
            raise Unknown("no plugin with this id is installed")
        m = store.get(plugin_id)
        shown = program(m)
        if m.server is None or shown is None:
            raise Stale(f"{plugin_id} has no own program")
        if not shown.command.isprintable():  # the list shows it cleaned, so what is sent back can never match
            raise ManifestError("its command has unprintable characters; approve it in a terminal")
        if allowed != shown:
            raise Stale(f"the own program of {plugin_id} is not the one that was shown")
        return store.approve_server(plugin_id, m.server.key())
