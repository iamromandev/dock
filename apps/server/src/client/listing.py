"""What the `plugins` message says about the installed plugins and, on request, about the catalog. The manifests
are read anew each time."""

from __future__ import annotations

from collections.abc import Callable

from hostkit import approve, manage
from hostkit.manifest import Command, Manifest, ManifestError
from hostkit.uimsg import sanitize


def installed(
    store, warn: Callable[[str, ManifestError], None], updates: dict[str, manage.Offer] | None = None
) -> list[dict]:
    """The installed plugins in their wire form; one that does not load is left out and passed to `warn`, unless
    `updates` has a newer version of it: then it is sent without commands."""
    updates = updates or {}
    items = []
    for pid, entry in store.index().items():
        offer = updates.get(pid)
        try:
            manifest = store.get(pid)
        except ManifestError as e:  # one bad manifest must not cost the client the other plugins
            warn(pid, e)
            if offer is not None:
                items.append(
                    {
                        "id": pid,
                        "version": sanitize(entry["version"]),
                        "description": "",
                        "commands": [],
                        "update": _update(store, offer, _old(store, pid)),
                    }
                )
            continue
        item = {
            "id": pid,
            "version": sanitize(manifest.version),
            "description": _text(manifest.description),
            "commands": [_describe(cmd) for cmd in manifest.commands],
        }
        if needs := manage.needs(manifest):
            item["needs"] = _clean(needs)
        if program := _program(manifest):
            item["program"] = {**program, "approved": store.server_granted(manifest)}
        if offer is not None:
            item["update"] = _update(store, offer, manifest)
        items.append(item)
    return items


def available(missing: list[manage.Offer]) -> list[dict]:
    """The catalog plugins that are not installed, in their wire form. No folder of theirs is sent."""
    items = []
    for offer in missing:
        m = offer.manifest
        item = {
            "id": m.id,
            "version": sanitize(m.version),
            "description": _text(m.description),
            "grants": _clean(manage.asks(m, None, None)),
            "needs": _clean(manage.needs(m)),
            "commands": [_offered(cmd) for cmd in m.commands],
        }
        if program := _program(m):
            item["program"] = program
        if offer.several:
            item["several"] = True
        items.append(item)
    return items


def _old(store, plugin_id: str) -> Manifest | None:
    """The manifest of an install that no longer loads, as far as it can still be read: what it was granted."""
    try:
        return store.get(plugin_id, any_api=True)
    except ManifestError:
        return None


def _update(store, offer: manage.Offer, old: Manifest | None) -> dict:
    new = offer.manifest
    update = {"version": sanitize(new.version), "adds": _clean(manage.asks(new, old, store))}
    if approve.server_added(new, old, store):  # the program only while it still needs a yes
        update["program"] = _program(new)
    if offer.several:
        update["several"] = True
    if needs := manage.needs(new):
        update["needs"] = _clean(needs)
    return update


def _program(m: Manifest) -> dict | None:
    program = manage.program(m)
    return None if program is None else {"command": sanitize(program.command), "port": program.port}


def _text(value) -> str:
    """Text of a manifest, which may be of any type."""
    return sanitize(value) if isinstance(value, str) else ""


def _clean(values: list[str]) -> list[str]:
    return [sanitize(v) for v in values]


def _offered(cmd: Command) -> dict:
    """A command of a plugin that is not installed: what a list and its search need."""
    entry = {"name": cmd.name, "summary": _text(cmd.summary), "keywords": _clean(cmd.keywords)}
    if cmd.ui is not None and "title" in cmd.ui:
        entry["title"] = cmd.ui["title"]
    return entry


def _describe(cmd: Command) -> dict:
    """One command: name, summary, declared inputs (None when undeclared), keywords and, only for a command that
    declares one, its `ui` section."""
    inputs = None if cmd.inputs is None else [
        {"name": i.name, "type": i.type, "required": i.required, "default": i.default} for i in cmd.inputs
    ]
    entry = {
        "name": cmd.name,
        "summary": _text(cmd.summary),
        "inputs": inputs,
        "keywords": _clean(cmd.keywords),
    }
    if cmd.ui is not None:
        entry["ui"] = cmd.ui
    return entry
