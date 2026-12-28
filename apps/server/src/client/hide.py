"""Error text without the host's folders: a client gets no view of them."""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

from hostkit import catalog
from hostkit.manifest import ManifestError

# the target of an escaping link in a plugin (hostkit.store): any text, also the one that ends it here, so up to the last
_LINK_TARGET = re.compile(r"(?<=outside the plugin folder \().*(?=\); plugin folders must)", re.DOTALL)
# a path that none of the known folders explains: in brackets, in quotes, or bare and then up to the next punctuation,
# since a folder's name may hold spaces; a URL of this machine is no path
_OTHER_PATH = re.compile(
    r"(?P<url>https?://(?:127\.0\.0\.1|localhost)(?::\d+)?(?:/[^\s'\"()]*)?)"
    r"|(?<=\()(?:\.\./|/)[^()]*(?=\))|(?<=')/[^']*(?=')|(?<![\w.~/>-])/[^\s'\"():;,][^'\"():;,\n]*"
)


def scrub(text: str, paths) -> str:
    """`text` without absolute host paths (longest first): clients get no view of the host's folders."""
    for p in sorted({str(p) for p in paths if len(str(p)) > 1}, key=len, reverse=True):
        text = text.replace(p, "<dock>")
    return text


def hide(text: str, cfg, store) -> str:
    """The text of a host error without any folder: dock's own, the catalog's, the temporary one and the user's, each
    as written and with its links resolved, and then whatever else looks like an absolute path."""
    folders = [store.home, cfg.dirs.in_dir, cfg.dirs.out_dir, tempfile.gettempdir(), Path.home(), *_catalog(store)]
    known = [str(f) for f in folders if f is not None]
    text = scrub(_LINK_TARGET.sub("<dock>", text), [*known, *(os.path.realpath(f) for f in known)])
    return _OTHER_PATH.sub(lambda m: m["url"] or "<dock>", text)


def _catalog(store) -> list[Path]:
    """The catalog's folders and those of its plugins, which may be links to somewhere else."""
    try:
        entries = catalog.paths(store)
    except ManifestError:
        return []
    builtin = catalog.builtin_dir()
    found = [] if builtin is None else [builtin]
    for entry in entries:
        found.append(entry)
        try:
            found += [plugin for plugin in entry.iterdir() if plugin.is_symlink()]
        except OSError:
            continue
    return found
