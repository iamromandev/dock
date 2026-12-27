"""What the `plugins` message says about the installed plugins. The manifests are read anew each time."""

from __future__ import annotations

from collections.abc import Callable

from hostkit.manifest import Command, ManifestError
from hostkit.uimsg import sanitize


def installed(store, warn: Callable[[str, ManifestError], None]) -> list[dict]:
    """The installed plugins in their wire form; one that does not load is left out and passed to `warn`."""
    items = []
    for pid in store.index():
        try:
            manifest = store.get(pid)
        except ManifestError as e:  # one bad manifest must not cost the client the other plugins
            warn(pid, e)
            continue
        description = manifest.description if isinstance(manifest.description, str) else ""
        items.append(
            {
                "id": pid,
                "version": sanitize(manifest.version),
                "description": sanitize(description),
                "commands": [_describe(cmd) for cmd in manifest.commands],
            }
        )
    return items


def _describe(cmd: Command) -> dict:
    """One command: name, summary, declared inputs (None when undeclared), keywords and, only for a command that
    declares one, its `ui` section."""
    inputs = None if cmd.inputs is None else [
        {"name": i.name, "type": i.type, "required": i.required, "default": i.default} for i in cmd.inputs
    ]
    entry = {
        "name": cmd.name,
        "summary": sanitize(cmd.summary) if isinstance(cmd.summary, str) else "",
        "inputs": inputs,
        "keywords": [sanitize(k) for k in cmd.keywords],
    }
    if cmd.ui is not None:
        entry["ui"] = cmd.ui
    return entry
