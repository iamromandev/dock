"""dock flow resume: continue a failed or interrupted flow run from the step that broke."""

from __future__ import annotations

import os
import sys
import time
import tomllib
from collections.abc import Callable
from pathlib import Path

from hostkit import flow, flowruns, isolation, uimsg
from hostkit.manifest import ManifestError
from hostkit.process import PluginError
from hostkit.store import Store

from src.commands.flow import (
    RECORD_ERRORS,
    USAGE,
    _err,
    _execute,
    _interrupted,
    _missing,
    _open,
    _show,
    confirm,
    missing_message,
)
from src.config import paths
from src.terminal.stdio import ask_stdin

_RESUMABLE = (
    "failed",
    "interrupted",
    "running",
)  # a record that says running, with its lock free, was cut short
_MAX_FROM_DIGITS = 6
_STATUS_ORDER = ("failed", "interrupted", "done", "no record", "unreadable")


def _usage(why: str | None = None) -> int:
    if why:
        _err(f"dock: flow resume: {uimsg.sanitize(why)}")
    else:
        print(USAGE, file=sys.stderr, end="")
    return 2


def _refuse(name: str, why: str) -> int:
    _err(f"dock: flow: {uimsg.sanitize(name)}: {uimsg.sanitize(why)}")
    return 1


def _parse(args: list[str]) -> tuple[bool, bool, int | None, str | None] | int:
    """(yes, keep, from, run name), or the exit code of a usage error."""
    yes = keep = False
    start: int | None = None
    names: list[str] = []
    seen_from = False
    it = iter(args)
    for a in it:
        if a in ("--yes", "-y"):
            yes = True
        elif a == "--keep":
            keep = True
        elif a == "--from" or a.startswith("--from="):
            value = a.partition("=")[2] if "=" in a else next(it, "")
            if seen_from:
                return _usage("--from given more than once")
            seen_from = True
            if not (value.isascii() and value.isdigit() and len(value) <= _MAX_FROM_DIGITS):
                return _usage("--from needs a step number")
            start = int(value)
        elif a.startswith("-"):
            return _usage(f"unknown option '{a}'")
        else:
            names.append(a)
    if len(names) > 1:
        return _usage()
    return yes, keep, start, names[0] if names else None


def _pick(runs: flowruns.Runs, name: str | None) -> tuple[str, flowruns.Lock, flowruns.Record] | int:
    """The run to resume with its lock held and its record loaded, or the exit code of a refusal."""
    if name is not None:
        try:
            flowruns.check_name(name)
            lock = runs.claim(name)
        except (flowruns.RunError, OSError) as e:
            return _refuse(name, str(e))
        if lock is None:
            return _refuse(name, "is still running")
        kept = False
        try:
            try:
                rec = runs.load(name)
            except flowruns.RunError as e:
                return _refuse(name, str(e))
            if rec.status == "done":
                return _refuse(name, "finished; nothing to resume")
            kept = True
            return name, lock, rec
        finally:
            if not kept:
                lock.release()
    # the listed status is a hint (a listing probes the locks): take the lock, then read the record
    for listed in runs.list():
        if listed.status not in _RESUMABLE or not listed.has_folder:
            continue
        try:
            lock = runs.claim(listed.name)
        except flowruns.RunError, OSError:
            continue
        if lock is None:
            continue
        kept = False
        try:
            try:
                rec = runs.load(listed.name)
            except flowruns.RunError:
                continue
            if rec.status in _RESUMABLE and _plain_folder(runs.work(listed.name)):
                kept = True
                return listed.name, lock, rec
        finally:
            if not kept:
                lock.release()
    _err("dock: flow: no flow run to resume")
    return 1


def _plain_folder(work: Path) -> bool:
    return work.is_dir() and not work.is_symlink()


def _enter(store: Store, name: str, rec: flowruns.Record) -> int | None:
    """Check the run's own folders and go to the out folder; the exit code of a refusal, else None. Nothing is created:
    a folder that is gone refuses. Nothing changes (cwd, store.dirs) until every check has passed."""
    if (
        rec.out_source not in flowruns.OUT_SOURCES
        or rec.in_source not in flowruns.IN_SOURCES
        or (rec.in_dir is None) != (rec.in_source == "current folder")
    ):
        return _refuse(name, "unreadable record")
    out = Path(rec.out_dir)
    in_dir = Path(rec.in_dir) if rec.in_dir is not None else None
    try:
        if not out.is_dir():
            return _refuse(name, f"its out folder {out} is gone")
        # as a normal run: a folder the user named (--in, --out) is checked now; the current folder and a [paths] in
        # folder are checked when a plugin that uses them launches (isolation.in_folder, isolation.prepare), which
        # resumed steps go through too (store.dirs keeps the recorded source)
        if rec.out_source != "current folder":
            isolation.check_mount(store, out, rec.out_source)
        if in_dir is not None and rec.in_source == "--in":
            if not in_dir.is_dir():
                return _refuse(name, f"its in folder {in_dir} is gone")
            isolation.check_mount(store, in_dir, rec.in_source, mode="read-only")
        os.chdir(out)
    except (ManifestError, OSError, ValueError) as e:
        _err(f"dock: flow resume: {uimsg.sanitize(str(e))}")
        return 1
    store.dirs = paths.Dirs(in_dir, out, rec.in_source, rec.out_source, Path(rec.start_dir))
    return None


def _show_resume(f: flow.Flow, store: Store, params: dict, first: int) -> None:
    """The step lines marked `reused` (before `first`) or `run`, then the Permissions block."""
    lines = flow.render(f, store, params=params)
    split = lines.index("") if "" in lines else len(lines)
    total = len(f.steps)
    marked = []
    for n, line in enumerate(lines[:split], 1):
        text = line.removeprefix(f"{n}. ")
        marked.append(f"[{n}/{total}] {'reused ' if n < first else 'run    '} {text}")
    _show(marked + lines[split:])


def _age(created: float, now: float) -> str:
    """At most 4 characters: a negative age is 0s, anything past 999 days is 999d."""
    seconds = max(0, int(now - created))
    if seconds >= 999 * 86400:
        return "999d"
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


def cmd_runs(store: Store, args: list[str]) -> int:
    if args:
        print(USAGE, file=sys.stderr, end="")
        return 2
    try:
        listed = flowruns.Runs(store.home).list()
    except OSError as e:
        _err(f"dock: flow: {uimsg.sanitize(str(e))}")
        return 1
    if not listed:
        print("no flow runs")
        return 0
    s = uimsg.sanitize
    now = time.time()
    rows = []
    for r in listed:
        steps = "-" if r.done is None or r.total is None else f"{r.done}/{r.total}"
        status = s(r.status)
        if not r.has_folder and r.status in ("failed", "interrupted", "done"):
            status += " (no folder)"  # the record is left, its work folder is gone
        rows.append((s(r.name), status, steps, _age(r.created, now), s(r.label or "")))
    widths = [max(len(row[i]) for row in rows) for i in range(4)]
    for row in rows:
        cells = [f"{row[i]:<{widths[i]}}" for i in range(4)]
        print("  ".join([*cells, row[4]]).rstrip())
    return 0


def _parse_rm(args: list[str]) -> tuple[bool, bool, str | None] | None:
    """(yes, all, run name), or None for a usage error."""
    yes = every = False
    names: list[str] = []
    for a in args:
        if a in ("--yes", "-y"):
            yes = True
        elif a == "--all":
            every = True
        elif a.startswith("-"):
            return None
        else:
            names.append(a)
    if len(names) > 1 or every == bool(names):  # a name or --all: both or neither is wrong
        return None
    return yes, every, names[0] if names else None


def _delete(runs: flowruns.Runs, name: str) -> bool:
    print(f"deleting {uimsg.sanitize(name)}...", file=sys.stderr, flush=True)
    try:
        runs.remove(name)
    except (flowruns.RunError, OSError) as e:
        _refuse(name, str(e))
        return False
    return True


def _agree(question: str, interactive: bool | None, ask: Callable[[str], str | None] | None) -> bool:
    """True when the user answers y; no terminal refuses. Ctrl-C propagates."""
    if interactive is None:
        interactive = sys.stdin.isatty() and sys.stderr.isatty()
    if not interactive:
        _err("dock: flow: needs a terminal to ask on; rerun with --yes to approve")
        return False
    answer = (ask or ask_stdin)(question)
    return answer is not None and answer.strip().lower() in ("y", "yes")


def cmd_rm(
    store: Store,
    args: list[str],
    interactive: bool | None = None,
    ask: Callable[[str], str | None] | None = None,
) -> int:
    parsed = _parse_rm(args)
    if parsed is None:
        print(USAGE, file=sys.stderr, end="")
        return 2
    yes, _every, name = parsed
    runs = flowruns.Runs(store.home)
    if name is not None:
        try:
            flowruns.check_name(name)
        except flowruns.RunError as e:
            return _refuse(name, str(e))
        try:
            if not _delete(runs, name):
                return 1
        except KeyboardInterrupt:
            return _cut_short(name, 0, 1)
        print(f"deleted {uimsg.sanitize(name)}")
        return 0
    try:
        listed = [r for r in runs.list() if r.status != "running"]
    except OSError as e:
        _err(f"dock: flow: {uimsg.sanitize(str(e))}")
        return 1
    names = [r.name for r in listed]
    if not names:
        print("no flow runs to delete")
        return 0
    if not yes:
        counts = [(s, sum(r.status == s for r in listed)) for s in _STATUS_ORDER]
        by_status = ", ".join(f"{n} {s}" for s, n in counts if n)
        try:
            if not _agree(f"Delete {_runs(len(names))} ({by_status})? [y/N] ", interactive, ask):
                return 1
        except KeyboardInterrupt:
            _err("")
            return 130
    gone = 0
    for n in names:
        try:
            gone += _delete(runs, n)
        except KeyboardInterrupt:
            return _cut_short(n, gone, len(names))
    if gone:
        print(f"deleted {_runs(gone)}")
    return 0 if gone == len(names) else 1


def _cut_short(name: str, gone: int, total: int) -> int:
    n = uimsg.sanitize(name)
    _err(f"interrupted; deleted {gone} of {total}; {n} may be partly deleted: run dock flow rm {n} to finish")
    return 130


def _runs(n: int) -> str:
    return f"{n} run" if n == 1 else f"{n} runs"


def cmd_resume(
    store: Store,
    args: list[str],
    runner: flow.StepRunner | None = None,
    interactive: bool | None = None,
    ask: Callable[[str], str | None] | None = None,
    verbose: bool = False,
) -> int:
    parsed = _parse(args)
    if isinstance(parsed, int):
        return parsed
    yes, keep, start, name = parsed
    dirs = store.dirs
    if dirs is not None and (dirs.in_source == "--in" or dirs.out_source == "--out"):
        return _usage("--in and --out are not used; the run keeps its own folders")
    runs = flowruns.Runs(store.home)
    picked = _pick(runs, name)
    if isinstance(picked, int):
        return picked
    name, lock, rec = picked
    try:
        return _resume(store, runs, name, rec, yes, keep, start, runner, interactive, ask, verbose)
    finally:
        lock.release()


def _resume(
    store: Store,
    runs: flowruns.Runs,
    name: str,
    rec: flowruns.Record,
    yes: bool,
    keep: bool,
    start: int | None,
    runner: flow.StepRunner | None,
    interactive: bool | None,
    ask: Callable[[str], str | None] | None,
    verbose: bool,
) -> int:
    work = runs.work(name)
    if work.is_symlink():
        return _refuse(name, "its work folder is not a plain folder")
    if not work.is_dir():
        return _refuse(name, f"its work folder is gone; remove it with: dock flow rm {name}")
    try:
        f = flow.from_json(tomllib.loads(rec.flow))
    except ValueError, TypeError, KeyError, RecursionError, flow.FlowError:
        return _refuse(name, "unreadable record")
    params = rec.params
    missing = _missing(f, store)
    if missing:
        for pid in missing:
            _err(missing_message("flow resume", pid))
        return 1
    errors = flow.check(f, store, params)
    if errors:
        for e in errors:
            _err(f"dock: flow: {uimsg.sanitize(str(e))}")
        return 1
    try:
        point, why = flowruns.resume_point(rec)
    except RECORD_ERRORS:
        return _refuse(name, "unreadable record")
    if point > len(f.steps) + 1:
        return _refuse(name, "unreadable record")
    first = point
    if start is not None:
        if not 1 <= start <= point:
            return _usage(f"--from must be between 1 and {point}")
        first = start
    refused = _enter(store, name, rec)  # only now: a bad --from must not move dock
    if refused is not None:
        return refused
    at = rec.failed_step if rec.failed_step is not None else len(rec.steps) + 1
    _err(f"resuming {name} ({'failed' if rec.status == 'failed' else 'interrupted'} at step {at})")
    if why:
        _err(f"{uimsg.sanitize(why)}; running again from step {first}")
    _show_resume(f, store, params, first)
    paths.warn_if_in_unused(store, [store.get(pid) for pid in dict.fromkeys(s.plugin for s in f.steps)])
    try:
        if not confirm(
            f,
            Path("resume.flow.toml"),
            paths.start_of(store),
            yes,
            interactive,
            ask,
            question="Resume this flow? [y/N] ",
            declined="flow not resumed",
            save=False,
        ):
            return 1
    except KeyboardInterrupt:
        _err("")
        return 130
    keep = keep or rec.keep
    session = None
    reopened = False
    try:
        try:  # the session first: when it cannot start, the record stays as it was
            runner, session = _open(store, runner, verbose, work)
        except (ManifestError, OSError, PluginError) as e:
            _err(f"dock: flow resume: {uimsg.sanitize(str(e))}")
            return 1
        try:
            runs.reopen(name, first, keep)
        except RECORD_ERRORS as e:
            return _refuse(name, f"cannot update the record: {e}")
        reopened = True
        return _execute(
            f,
            params,
            store,
            runner,
            work,
            keep,
            session,
            recorded=True,
            first=first,
            earlier=[s.outputs for s in rec.steps[: first - 1]],
        )
    except KeyboardInterrupt:
        return _interrupted(store, work, reopened)  # before the reopen the old outcome stays on the record
    finally:
        if session is not None:
            session.close()
