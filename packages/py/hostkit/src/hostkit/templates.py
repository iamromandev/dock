"""Flow templates: a flow TOML with a [template] table, found by name.

dock ships built-ins in <repo>/templates; users add their own in <dock home>/templates (the user's wins on the same
name). Only *.toml files directly in those folders count. Nothing here runs a plugin.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from hostkit import flow, uimsg

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


@dataclass(frozen=True)
class Template:
    name: str
    path: Path
    flow: flow.Flow


def builtin_dir(here: Path | None = None) -> Path | None:
    """<repo>/templates of the checkout dock runs from; None when there is none (a packaged install).

    Recognised like hostkit.catalog.builtin_dir: this file must be packages/py/hostkit/src/hostkit/templates.py of
    that checkout. `here` is this file's path (tests give another)."""
    here = here or Path(__file__).resolve()
    repo = here.parents[5]
    marker = repo / "packages" / "py" / "hostkit" / "src" / "hostkit" / "templates.py"
    if not marker.is_file() or marker.resolve() != here:
        return None
    folder = repo / "templates"
    return folder if folder.is_dir() else None


def user_dir(store) -> Path:
    return store.home / "templates"


def _load_dir(folder: Path | None, warn: Callable[[str], None]) -> dict[str, Template]:
    found: dict[str, Template] = {}
    if folder is None:
        return found
    try:
        real_dir = folder.resolve()
        entries = sorted(folder.iterdir())
    except OSError:
        return found  # missing or unreadable: no templates
    for path in entries:
        if path.suffix != ".toml" or not NAME.fullmatch(path.stem):
            continue
        t = _load_one(path, real_dir, warn)
        if t is not None:
            found[t.name] = t
    return found


def _load_one(path: Path, real_dir: Path, warn: Callable[[str], None]) -> Template | None:
    name = path.stem
    try:
        if not path.is_file():
            return None
        if not path.resolve().is_relative_to(real_dir):
            return None  # a symlink to somewhere else
        f = flow.load_toml(path)
        if f.template is None:
            raise flow.FlowError(None, "no [template] table")
    except (flow.FlowError, OSError) as e:
        warn(f"template {name}: {uimsg.sanitize(str(e))}")
        return None
    return Template(name, path, f)


def load_all(store, warn: Callable[[str], None]) -> dict[str, Template]:
    """Built-in templates, then the user's (same name: the user's wins); bad files warn and are skipped."""
    found = _load_dir(builtin_dir(), warn)
    found.update(_load_dir(user_dir(store), warn))
    return found


def find(store, name: str, warn: Callable[[str], None]) -> Template | None:
    if not NAME.fullmatch(name):
        return None
    for folder in (user_dir(store), builtin_dir()):  # only this name's file: unrelated broken ones stay quiet
        if folder is None:
            continue
        try:
            real_dir = folder.resolve()
        except OSError:
            continue
        t = _load_one(folder / f"{name}.toml", real_dir, warn)
        if t is not None:
            return t
    return None


def missing(t: Template, store) -> list[str]:
    """Plugin ids of the template's steps that are not installed, in step order, once each."""
    index = store.index()
    return [pid for pid in dict.fromkeys(s.plugin for s in t.flow.steps) if pid not in index]
