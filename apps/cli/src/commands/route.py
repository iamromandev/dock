"""Keyword routing for the interactive shell: an unknown request ("play music") is matched to one plugin command."""

from __future__ import annotations

import shlex
from dataclasses import dataclass

from hostkit import catalog
from hostkit.inputs import UsageError, parse_for
from hostkit.manifest import Manifest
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
class Install:
    match: catalog.Match  # not installed: a new plugin, or (installed_version set) a newer copy that has the command
    command: str
    args: list[str]


@dataclass(frozen=True)
class Fallback:
    candidates: list[catalog.Match]
    hint: str | None = None  # the catalog's "unknown command" message, when a catalog plugin has the first word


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


def route(store: Store, words: list[str]) -> Run | Install | Fallback:
    available = catalog.load(store)  # read once for every search and the hint below
    found = catalog.search(store, words, available=available)
    if not found:
        first = words[0].lower()
        found = [m for m in catalog.search(store, [first], available=available)
                 if first in (k.lower() for k in m.keywords)]
    found = _unique(found)
    if len(found) != 1:
        return Fallback(found, catalog.hint(store, words[0], available=available))
    match = found[0]
    # an installed match: resolve may raise ManifestError (a broken installed manifest); the shell catches it
    manifest = store.resolve(f"{match.plugin}:{match.name}")[0] if match.installed else match.manifest
    try:
        parse_for(manifest, match.name, words)
    except UsageError:
        return Fallback([match])
    if match.installed:
        return Run(manifest, match.name, words)
    return Install(match, match.name, words)


def planner_ready(store: Store) -> bool:
    index = store.index()
    return BRAIN_ID in index and LLM_ID in index


def describe(r: Run | Install) -> str:
    if isinstance(r, Run):
        return sanitize("→ " + shlex.join([r.command, *r.args]))
    m = r.match
    what = f"update {m.plugin} {m.installed_version} → {m.version}" if m.installed_version \
        else f"{m.plugin} {m.version}, not installed"
    return sanitize(f"→ {shlex.join([r.command, *r.args])} ({what})")


def question(r: Install) -> str:
    m = r.match
    if m.installed_version:
        return sanitize(f"Update {m.plugin} {m.installed_version} → {m.version} and run it? [y/N] ")
    return sanitize(f"Install {m.plugin} {m.version} and run it? [y/N] ")


def candidate_lines(cands: list[catalog.Match], limit: int = 5) -> list[str]:
    from src import main  # lazy: main imports the shell, which imports this module

    return [sanitize(main.search_line(m)) for m in cands[:limit]]
