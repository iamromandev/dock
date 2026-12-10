"""Permission prompts: what a plugin asks for, and whether the user approves it."""

from __future__ import annotations

import os
from collections.abc import Callable

from hostkit.manifest import Manifest
from hostkit.notice import default_notice

ORDER = ("network", "fs:write:cwd", "fs:read:in")

Grant = tuple[
    str, str
]  # ("perm", permission) or ("env", NAME): tagged, so one kind never stands in for the other


def _tagged(m: Manifest) -> list[Grant]:
    """network, fs:write:cwd, other permissions in manifest order, then env names; no duplicates."""
    first = [p for p in ORDER if p in m.permissions]
    rest = [p for p in m.permissions if p not in ORDER]
    out: list[Grant] = []
    extra = [("server", m.server.key())] if m.server else []
    for g in [*(("perm", p) for p in [*first, *rest]), *(("env", n) for n in m.env), *extra]:
        if g not in out:
            out.append(g)
    return out


def _folder(path) -> str:
    """A folder for a prompt: `~/…` when it is under the home directory."""
    home = os.path.expanduser("~").rstrip(os.sep)
    text = str(path)
    if home and (text == home or text.startswith(home + os.sep)):  # a home of "/" or "" would hide every path
        text = "~" + text[len(home) :]
    return text if text.isprintable() else text.encode("unicode_escape").decode("ascii")


def _show(grant: Grant, dirs=None, writes: bool = False) -> str:
    """`dirs` names the out and in folders: only run-time prompts pass it (an install is folder-independent).

    `writes` says the plugin also has fs:write:cwd: its in folder is then mounted read-write when it is the out folder."""
    kind, value = grant
    if (
        grant == ("perm", "fs:write:cwd") and dirs is not None and dirs.out_source != "current folder"
    ):  # name the folder only when --out / [paths] moved it
        return f"{value} → {_folder(dirs.out_dir)}"
    if grant == ("perm", "fs:read:in") and dirs is not None:
        folder = dirs.in_dir if dirs.in_dir is not None else dirs.out_dir
        mode = "same folder as fs:write:cwd, read-write" if writes and folder == dirs.out_dir else "read-only"
        return f"{value} → {_folder(folder)} ({mode})"
    port = ""
    if kind == "server":  # the key ends in " :<port>"
        value, _, port = value.rpartition(" :")
    if not value.isprintable():  # a terminal control sequence must not reach the prompt
        value = value.encode("unicode_escape").decode("ascii")
    if kind == "server":
        return f"host:server ({value} on port {port})"
    return value if kind == "perm" else f"env {value}"


def grants(m: Manifest, dirs=None) -> list[str]:
    """Display strings: permissions (network, fs:write:cwd first), then `env <NAME>` per env name.

    With `dirs` (paths.Dirs) set by --out or [paths], fs:write:cwd shows the folder it will write to."""
    writes = "fs:write:cwd" in m.permissions
    return [_show(g, dirs, writes) for g in _tagged(m)]


def keys(m: Manifest) -> list[str]:
    """Every grant as `<kind>:<value>` (perm, env, server), folder-independent: what an approval of the plugin covers."""
    return [f"{kind}:{value}" for kind, value in _tagged(m)]


def _have(old: Manifest | None, store=None) -> set[Grant]:
    """The grants `old` already holds. With `store`, a [server] counts only when the user approved it (an install
    from before the grant, or one that went without it, holds none)."""
    if old is None:
        return set()
    have = set(_tagged(old))
    if store is not None and not store.server_granted(old):
        have = {g for g in have if g[0] != "server"}
    return have


def added(new: Manifest, old: Manifest | None, store=None) -> list[str]:
    """The grants of `new` that `old` does not have; all of them when `old` is None. See _have for `store`."""
    have = _have(old, store)
    return [_show(g) for g in _tagged(new) if g not in have]


def server_added(new: Manifest, old: Manifest | None, store=None) -> bool:
    """Whether `new` has a [server] grant that `old` lacks (a changed command line or port counts)."""
    return new.server is not None and ("server", new.server.key()) not in _have(old, store)


def server_line(m: Manifest) -> str:
    """`host:server (<cmd args> on port <p>)` for the manifest's [server]."""
    assert m.server is not None
    return _show(("server", m.server.key()))


class Approver:
    def __init__(
        self,
        yes: bool,
        interactive: bool,
        ask: Callable[[str], str | None],
        notice: Callable[[str], None] | None = None,
    ):
        self.yes = yes
        self.interactive = interactive  # whether there is a terminal to ask on: the caller decides
        self.ask = ask
        self.notice = notice or default_notice

    def decide(self, line: str, question: str) -> str:
        """ "yes", "no" (declined) or "refused" (no terminal to ask on). Ctrl-C propagates."""
        if self.yes:
            self.notice(line)
            return "yes"
        if not self.interactive:
            self.notice(f"dock: {line}; rerun with --yes to approve")
            return "refused"
        self.notice(line)
        answer = self.ask(question)
        if answer is None:
            return "no"
        return "yes" if answer.strip().lower() in ("y", "yes") else "no"

    def server(self, m: Manifest) -> bool:
        """Whether the user allows the plugin's [server]. --yes never does: it takes a terminal and a typed yes."""
        line = server_line(m)
        if not self.interactive:
            self.notice(
                f"dock: {m.id} is installed without {line}; rerun interactively to approve host:server"
            )
            return False
        answer = self.ask(f"Allow {line}? [y/N] ")
        return answer is not None and answer.strip().lower() in ("y", "yes")

    def route(self, plugin_id: str, server: str, peer: str) -> str:
        """ "yes", "no" or "refused" (no terminal) for a plugin using a server on a paired machine. Like `server`,
        --yes never allows it: it takes a terminal and a typed yes."""
        if not self.interactive:
            return "refused"
        answer = self.ask(
            f"Allow {plugin_id} to use the {server} server on {peer}? This covers only that server. While a "
            "routed run is active, local processes and containers with network access can reach that "
            "peer server through a local port. [y/N] "
        )
        return "yes" if answer is not None and answer.strip().lower() in ("y", "yes") else "no"

    def host_build(self, folder: str) -> str:
        """ "yes", "no" or "refused" (no terminal and no --yes) for the first build of a folder by `dock host`.
        Unlike a mesh route, --yes answers it."""
        return self.decide(
            f"building {folder} runs its dependency installs (and its Dockerfile) with network access",
            f"Build and host {folder}? Its dependency installs (and its Dockerfile) run with network access. [y/N] ",
        )
