"""dock host <folder>|list|logs|stop: run your own Python web API from a folder in a sandboxed container."""

from __future__ import annotations

import re
import sys
from collections.abc import Callable
from pathlib import Path

from hostkit import approve, uimsg
from hostkit.host import apps, consent
from hostkit.host.errors import HostError
from hostkit.host.runtime import Runner, for_store

USAGE = """\
usage: dock host <folder> [--name <name>] [--port <port>] [--app mod:obj] [--cmd <command>]
                          [--env K=V]... [--replace] [--rebuild] [--allow-root] [--yes]
       dock host list
       dock host logs <name> [-f] [--tail N]
       dock host stop <name> | --all
         (a folder literally called list, logs or stop: write ./list)
"""

_ENV = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*", re.DOTALL)
VALUE_FLAGS = ("--name", "--port", "--app", "--cmd", "--env")


def _err(text: str) -> None:
    print(text, file=sys.stderr)


def _note(text: str) -> None:
    print(uimsg.sanitize(text, newlines=True), file=sys.stderr)


def _number(text: str) -> int | None:
    return int(text) if text.isascii() and text.isdigit() else None


def _start_args(rest: list[str]) -> dict | None:
    """The keyword arguments of apps.start (and the folder), or None for a bad command line."""
    opts: dict = {"folder": None, "name": None, "port": None, "app": None, "cmd": None, "env": {}, "replace": False,
            "rebuild": False, "allow_root": False, "yes": False}
    items = list(rest)
    while items:
        item = items.pop(0)
        if item in ("--replace", "--rebuild", "--allow-root", "--yes"):
            opts[item[2:].replace("-", "_")] = True
        elif item in VALUE_FLAGS:
            if not items:
                return None
            value = items.pop(0)
            if item == "--env":
                if not _ENV.fullmatch(value):
                    return None
                k, _, v = value.partition("=")
                opts["env"][k] = v
            elif item == "--port":
                opts["port"] = _number(value)
                if opts["port"] is None:
                    return None
            else:
                opts[item[2:]] = value
        elif item.startswith("-") or opts["folder"] is not None:
            return None
        else:
            opts["folder"] = item
    return opts if opts["folder"] is not None else None


def _logs_args(rest: list[str]) -> tuple[str, bool, int | None] | None:
    name, follow, tail = None, False, None
    items = list(rest)
    while items:
        item = items.pop(0)
        if item == "-f":
            follow = True
        elif item == "--tail":
            tail = _number(items.pop(0)) if items else None
            if tail is None:
                return None
        elif item.startswith("-") or name is not None:
            return None
        else:
            name = item
    return (name, follow, tail) if name is not None else None


def cmd_host(store, args: list[str], *, runner: Runner | None = None, interactive: bool | None = None,
             ask: Callable[[str], str | None] | None = None) -> int:
    """`runner` replaces the container runtime (tests); by default the configured one is found when first needed.
    `interactive` and `ask` replace the terminal check and the prompt (tests)."""
    sub, rest = (args[0] if args else ""), args[1:]
    try:
        if sub == "list" and not rest:
            return _list(runner or for_store(store))
        if sub == "logs":
            parsed = _logs_args(rest)
            if parsed is not None:
                return apps.logs(runner or for_store(store), parsed[0], follow=parsed[1], tail=parsed[2])
        elif sub == "stop" and len(rest) == 1:
            return _stop(runner or for_store(store), None if rest[0] == "--all" else rest[0], rest[0] == "--all")
        elif sub not in ("list", "stop") and args:
            opts = _start_args(args)
            if opts is not None:
                return _start(store, runner or for_store(store), opts, interactive, ask)
    except HostError as e:
        _err(f"dock: host: {uimsg.sanitize(str(e), newlines=True)}")
        return 1
    _err(USAGE.rstrip())
    return 2


def _start(store, runner: Runner, o: dict, interactive: bool | None, ask: Callable[[str], str | None] | None) -> int:
    from src.terminal.stdio import ask_stdin, tty

    approver = approve.Approver(o["yes"], tty() if interactive is None else interactive, ask or ask_stdin, store.notice)
    name, url = apps.start(runner, o["name"], o["folder"], port=o["port"], app=o["app"], cmd=o["cmd"],
                           env=o["env"], replace=o["replace"], rebuild=o["rebuild"], allow_root=o["allow_root"], say=_note,
                           confirm=lambda folder: consent.ensure(Path(store.home), folder, approver))
    print(f"{name} is running at {url}")
    print(f"logs: dock host logs {name}   stop: dock host stop {name}")
    return 0


def _list(runner: Runner) -> int:
    found = apps.list_apps(runner)
    if not found:
        print("no hosted apps: start one with 'dock host <folder>'")
        return 0
    rows = [("NAME", "PORT", "STATUS", "FOLDER")] + [
        (uimsg.sanitize(a.name), str(a.port or "-"), uimsg.sanitize(a.status), uimsg.sanitize(a.folder)) for a in found
    ]
    widths = [max(len(r[i]) for r in rows) for i in range(3)]
    for r in rows:
        print("  ".join(c.ljust(w) for c, w in zip(r[:3], widths, strict=True)) + "  " + r[3])
    return 0


def _stop(runner: Runner, name: str | None, everything: bool) -> int:
    if name is not None and name.startswith("-") and not everything:
        raise HostError(f"unknown option '{name}'")
    stopped = apps.stop(runner, name, all_apps=everything)
    print(f"stopped {', '.join(stopped)}" if stopped else "no hosted apps to stop")
    return 0
