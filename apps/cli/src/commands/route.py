"""Keyword routing for the interactive shell: an unknown request ("play music") is matched to one plugin command."""

from __future__ import annotations

import shlex
import sys
from dataclasses import dataclass

from hostkit import catalog
from hostkit.inputs import UsageError, parse_for
from hostkit.manifest import Manifest, ManifestError
from hostkit.store import Store
from hostkit.uimsg import sanitize

from src.commands.flow import BRAIN_ID

LLM_ID = "dev.dock.llm"


@dataclass(frozen=True)
class Run:
    manifest: Manifest
    command: str
    args: list[str]


@dataclass(frozen=True)
class Fallback:
    candidates: list[catalog.Match]
    hint: str | None = None  # how to install a catalog plugin that matches, or the catalog's "unknown command" message


def _unique(matches: list[catalog.Match]) -> list[catalog.Match]:
    """One match per (plugin, command), the installed one first; a plugin in several catalog folders stays several."""
    kept: dict[tuple[str, str], list[catalog.Match]] = {}
    for m in matches:
        kept.setdefault((m.plugin, m.name), []).append(m)
    out: list[catalog.Match] = []
    for group in kept.values():
        installed = [m for m in group if m.installed]
        out.extend(installed[:1] or group)
    return out


def _accepts(manifest: Manifest, command: str, words: list[str]) -> bool:
    try:
        parse_for(manifest, command, words)
    except UsageError:
        return False
    return True


def route(store: Store, words: list[str]) -> Run | Fallback:
    """One installed match runs; anything else is a fallback. Catalog plugins only ever make a hint."""
    try:
        available = catalog.load(store)  # read once for every search and the hint below
    except (OSError, ManifestError) as e:  # a broken catalog config must not break installed plugins
        print(f"dock: catalog skipped: {sanitize(str(e))}", file=sys.stderr)
        available = []
    found = catalog.search(store, words, available=available)
    full_words = {(m.plugin, m.name, m.folder) for m in found}
    if not any(m.installed for m in found):
        first = words[0].lower()
        found += [m for m in catalog.search(store, [first], available=available)
                  if first in (k.lower() for k in m.keywords)]
    found = _unique(found)
    installed = [m for m in found if m.installed]
    if len(installed) == 1:
        match = installed[0]
        # resolve may raise ManifestError (a broken installed manifest); the shell catches it
        manifest = store.resolve(f"{match.plugin}:{match.name}")[0]
        if _accepts(manifest, match.name, words):
            return Run(manifest, match.name, words)
    only_catalog = list({(m.plugin, m.name, m.folder): m for m in found if not m.installed}.values())
    if len(only_catalog) == 1:
        m = only_catalog[0]
        named = " ".join(words) if (m.plugin, m.name, m.folder) in full_words else words[0]
        hint = f"{named} needs {m.plugin}; install it with: {m.install}"
    else:
        hint = catalog.hint(store, words[0], available=available)
    return Fallback(installed, hint)


def planner_ready(store: Store) -> bool:
    index = store.index()
    return BRAIN_ID in index and LLM_ID in index


def describe(r: Run) -> str:
    return sanitize("→ " + shlex.join([r.command, *r.args]))


def candidate_lines(cands: list[catalog.Match], limit: int = 5) -> list[str]:
    from src import main  # lazy: main imports the shell, which imports this module

    return [sanitize(main.search_line(m)) for m in cands[:limit]]
