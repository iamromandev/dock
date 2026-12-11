"""dock jobs [list]|send|log|get|cancel|retry|rm: run a long dock job on an idle paired machine that accepts jobs."""

from __future__ import annotations

import codecs
import contextlib
import os
import sys
import time
from pathlib import Path

from hostkit import flow, uimsg
from hostkit import notify as notifier
from hostkit.inputs import UsageError, parse_for
from hostkit.manifest import ManifestError
from hostkit.mesh import jobclient, jobs, jobwatch
from hostkit.mesh.jobclient import JobError

from src.commands import flow as flow_cmd
from src.config import paths

DIM, RESET = "\x1b[2m", "\x1b[0m"

USAGE = """\
usage: dock jobs [list]
       dock jobs send [--on <peer>] [--in DIR] [--out DIR] <plugin command [args...]>
       dock jobs send [--on <peer>] [--in DIR] [--out DIR] flow run [--yes] <file|template> [name=value...]
       dock jobs send [--on <peer>] [--in DIR] [--out DIR] --wait [--no-get] [--quiet] <command...>
       dock jobs watch [--no-get] [--quiet] [<id>...]
       dock jobs log <id> [--follow]
       dock jobs get <id> [--to DIR]
       dock jobs cancel <id>
       dock jobs retry [--fresh] <id>
       dock jobs rm <id> [--force]
"""


def _err(text: str) -> None:
    print(text, file=sys.stderr)


def _say(text: object) -> str:
    return uimsg.sanitize(str(text))


def _ago(seconds: float) -> str:
    s = max(0, int(seconds))
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if s >= size:
            return f"{s // size}{unit}"
    return f"{s}s"


def _table(rows: list[jobclient.Row], now: float) -> list[str]:
    head = ("ID", "PEER", "STATUS", "AGE", "TIME", "EXIT", "LABEL")
    cells = [head]
    for r in rows:
        took = "-" if r.started is None else _ago((now if r.ended is None else r.ended) - r.started)
        cells.append(
            (
                _say(r.id),
                _say(r.peer),
                _say(r.status) + (", fetched" if r.status == "done" and r.fetched else ""),
                _ago(now - r.sent),
                took,
                "-" if r.exit is None else str(r.exit),
                _say(r.label),
            )
        )
    widths = [max(len(c[i]) for c in cells) for i in range(6)]
    lines = []
    for c in cells:
        lines.append("  ".join(v.ljust(w) for v, w in zip(c[:6], widths, strict=True)) + "  " + c[6])
    for r in rows:
        if r.error and r.error != f"exit {r.exit}":  # the EXIT column already says that
            lines.append(f"  {_say(r.id)}: {_say(r.error)}")
        if r.note:
            lines.append(f"  {_say(r.id)}: {_say(r.note)}")
    return lines


def _list(store) -> int:
    rows = jobclient.list_jobs(store)
    if not rows:
        print("no jobs sent from this machine: dock jobs send <command>")
        return 0
    for line in _table(rows, time.time()):
        print(line)
    return 0


_SWITCHES = ("--wait", "--no-get", "--quiet")


def _flags(rest: list[str]) -> tuple[dict[str, str], list[str]] | None:
    """The leading --on/--in/--out (also `--on=x`) and the valueless --wait/--no-get/--quiet (value "") of `send`;
    the first other word ends them. None: malformed (--no-get and --quiet only go with --wait)."""
    found: dict[str, str] = {}
    items = list(rest)
    while items and items[0].startswith("-") and items[0] != "--":
        flag, eq, value = items.pop(0).partition("=")
        if flag in _SWITCHES and not eq and flag not in found:
            found[flag] = ""
            continue
        if flag not in ("--on", "--in", "--out") or flag in found:
            return None
        if not eq:
            if not items or items[0].startswith("-"):
                return None
            value = items.pop(0)
        if not value:
            return None
        found[flag] = value
    if "--wait" not in found and ("--no-get" in found or "--quiet" in found):
        return None
    return found, items


class _Progress:
    """The upload/download line on stderr, shown only on a terminal."""

    def __init__(self, enabled: bool, verb: str):
        self.enabled, self.verb, self.width = enabled, verb, 0

    def __call__(self, done: int, total: int, rel: str) -> None:
        if not self.enabled:
            return
        line = f"{self.verb} {done / 1e6:.1f} / {total / 1e6:.1f} MB  {_say(rel)}"
        print("\r" + line.ljust(self.width), end="", file=sys.stderr, flush=True)
        self.width = len(line)

    def clear(self) -> None:
        if self.enabled and self.width:
            print("\r" + " " * self.width + "\r", end="", file=sys.stderr, flush=True)
            self.width = 0


def _dirs(store, given: dict[str, str]) -> tuple[Path, Path, bool]:
    """(in folder, out folder, whether --in was given): each from this command's flag, else from the flag of
    `dock --in X jobs …`, else what dock resolves (a [paths] default or the current folder)."""
    start = paths.start_of(store)
    glob = store.dirs
    flag_in = given.get("--in")
    flag_out = given.get("--out")
    if glob is not None:
        if flag_in is None and glob.in_dir is not None and glob.in_source == "--in":
            flag_in = str(glob.in_dir)
        if flag_out is None and glob.out_source == "--out":
            flag_out = str(glob.out_dir)
    if flag_in is None and flag_out is None and glob is not None:
        dirs = glob
    else:
        dirs = paths.resolve(store, flag_in, flag_out, start)
    return (dirs.in_dir or dirs.out_dir), dirs.out_dir, dirs.in_source == "--in"


def _plugin_job(store, words: list[str], in_dir: Path, out_dir: Path, in_given: bool):
    """The job for `<plugin command args…>`, checked like a direct run; or an exit code."""
    try:
        manifest, command = store.resolve(words[0])
        if not command or ":" in command or manifest.command(command) is None:
            raise ManifestError(f"{_say(words[0])}: no command '{_say(command)}' in {_say(manifest.id)}")
        parse_for(manifest, command, words[1:])
    except ManifestError as e:
        _err(f"dock: {_say(e)}")
        return 1
    except UsageError as e:
        _err(f"dock: {_say(words[0])}: {_say(e)}")
        return 2
    return jobclient.build_job(
        [f"{manifest.id}:{command}", *words[1:]],
        cwd=paths.start_of(store),
        in_dir=in_dir,
        out_dir=out_dir,
        in_given=in_given,
        needs=[(manifest.id, manifest.version)],
    )


def _flow_job(
    store, words: list[str], in_dir: Path, out_dir: Path, in_given: bool, interactive: bool | None, ask
):
    """The job for `flow run …`: the flow is loaded, shown and approved here (as `dock queue add` does) and its
    bound copy is what the peer runs; or an exit code."""
    if "--keep" in words:
        _err("dock: jobs: --keep is not supported for a job: the peer keeps no work folder")
        return 2
    plan = flow_cmd.prepare(store, "run", words[2:])
    if isinstance(plan, int):
        return plan
    for name, value in plan.params.items():
        if isinstance(value, str) and _braced(value):
            return _braces_refused(name)
    flow_cmd.show_plan(store, plan)
    if not flow_cmd.confirm(
        plan.f,
        plan.path,
        paths.start_of(store),
        plan.yes,
        interactive,
        ask,
        plan.params,
        question="Send this flow? [y/N] ",
        declined="not sent",
        save=False,
    ):
        return 1
    try:
        grants = flow.grants_summary(plan.f, store)
        installed = [store.get(pid) for pid in dict.fromkeys(step.plugin for step in plan.f.steps)]
    except ManifestError as e:
        _err(f"dock: {_say(e)}")
        return 1
    needs = sorted((m.id, m.version) for m in installed)
    name = plan.rest[0] if plan.template else os.path.basename(plan.path)  # not this machine's folders
    start = paths.start_of(store)
    # a text value that could be a file name (not long, no line break) is offered as one; any other stays text
    names = [n for n, v in plan.params.items() if isinstance(v, str) and _could_be_name(v)]
    job = jobclient.build_job(  # a param value that names a file inside the in/out folder is a file to send
        [plan.params[n] for n in names],
        cwd=start,
        in_dir=in_dir,
        out_dir=out_dir,
        in_given=in_given,
        needs=needs,
        kind="flow",
        grants=grants,
    )
    params = dict(plan.params)
    shown: dict[str, str] = {}  # what the label says of a param: never a folder of this machine
    for n, word in zip(names, job.args, strict=True):
        if isinstance(word, dict):  # the peer runs in its out/ folder: a file of its in/ folder is beside it
            up = job.files[word["file"]]
            params[n] = up.rel if up.root == "out" else f"../in/{up.rel}"
            shown[n] = up.rel
            if _braced(params[n]):  # a link whose real name has { }
                return _braces_refused(n)
        elif _is_file(start / word):
            shown[n] = os.path.basename(word)
            _err(
                f"dock: jobs: '{_say(n)}' names {_say(word)}, which is not inside the in or out folder: not sent"
            )
    words = ["flow", "run", name]
    for given in plan.rest[1:]:
        key = given.partition("=")[0]
        if "=" in given and isinstance(params.get(key), str):
            words.append(f"{key}={shown.get(key, params[key])}")
    job.label = "".join(c for c in " ".join(words) if c.isprintable())[: jobs.MAX_LABEL] or "job"
    job.args = []
    job.flow = flow.to_toml(flow.bind(plan.f, params))
    return job


def _braced(value: str) -> bool:
    return "{" in value or "}" in value


def _could_be_name(value: str) -> bool:
    return len(value) <= jobs.MAX_ARG and "\0" not in value and "\n" not in value


def _braces_refused(name: str) -> int:
    _err(
        f"dock: jobs: the value of '{_say(name)}' has {{ }} text: a job's values are taken as written "
        "({work} and {steps...} would mean something else on the other machine)"
    )
    return 2


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError, ValueError:
        return False


def _send(store, rest: list[str], tty: bool, ask) -> int:
    parsed = _flags(rest)
    if parsed is None or not parsed[1]:
        _err(USAGE.rstrip())
        return 2
    given, words = parsed
    try:
        in_dir, out_dir, in_given = _dirs(store, given)
    except ManifestError as e:
        _err(f"dock: {_say(e)}")
        return 1
    if words[:2] == ["flow", "run"]:
        interactive = tty if ask is not None else tty and sys.stdin.isatty()
        job = _flow_job(store, words, in_dir, out_dir, in_given, interactive, ask)
    else:
        job = _plugin_job(store, words, in_dir, out_dir, in_given)
    if isinstance(job, int):
        return job
    peer, notes = jobclient.choose_peer(store, job, on=given.get("--on"))
    progress = _Progress(tty, f"-> {_say(peer.name)}")
    try:
        job_id = jobclient.send(store, job, peer, out_dir=out_dir, progress=progress)
    finally:
        progress.clear()
    if tty:  # the machines that were ruled out, as a quiet aside
        for note in notes:
            _err(f"{DIM}{_say(note)}{RESET}")
    print(f"sent {_say(job_id)} to {_say(peer.name)}: {_say(job.label)}")
    print(
        f"follow it with: dock jobs log {_say(job_id)} --follow; fetch the results with: dock jobs get {_say(job_id)}"
    )
    if "--wait" in given:
        return _watch(store, [job_id], get="--no-get" not in given, quiet="--quiet" in given, tty=tty)
    return 0


class _Status:
    """The counts of what is still watched, on one line of stderr, only on a terminal; cleared before any other print."""

    def __init__(self, enabled: bool):
        self.enabled, self.shown = enabled, False

    def show(self, counts: dict[str, int]) -> None:
        if not self.enabled:
            return
        parts = [f"{n} {status}" for status, n in counts.items()]
        print(
            f"\r\x1b[Kwatching {sum(counts.values())}: {', '.join(parts)}",
            end="",
            file=sys.stderr,
            flush=True,
        )
        self.shown = True

    def clear(self) -> None:
        if self.shown:
            print("\r\x1b[K", end="", file=sys.stderr, flush=True)
            self.shown = False


def _fetch(store, job_id: str, tty: bool) -> bool:
    """Fetch the outputs of a finished job and say what was written; False (and a line on stderr) when that failed."""
    try:
        before = jobclient.fetched_at(store, job_id)
    except JobError, OSError:  # the record is gone (dock jobs rm elsewhere): not fetched
        before = None
    if before:
        print(
            f"{_say(job_id)} was already fetched {_ago(time.time() - before)} ago; not fetching again "
            f"(dock jobs get {_say(job_id)} fetches new copies)"
        )
        return True
    progress = _Progress(tty, "<-")
    try:
        written = jobclient.get_outputs(store, job_id, progress=progress)
    except (JobError, OSError) as e:
        progress.clear()
        why = e.strerror or e if isinstance(e, OSError) else e
        _err(f"dock: jobs: {_say(job_id)}: {_say(why)}")
        return False
    progress.clear()
    if not written:
        print(f"{_say(job_id)} produced no output files")
    for path in written:
        print(f"wrote {_say(path)}")
    return True


def _ended(store, row: jobclient.Row, *, get: bool, tty: bool) -> tuple[str, bool]:
    """Print the line of a job that ended; (the word for the notification, whether all went well)."""
    shown, label = _say(row.id), _say(row.label)
    if row.reach == "gone":
        print(f"{shown} is gone: {_say(row.note or 'no longer there')}")
        return "gone", False
    if row.status == "done":
        took = "-" if row.started is None or row.ended is None else _ago(row.ended - row.started)
        print(f"{shown} done in {took}: {label}")
        if get and not _fetch(store, row.id, tty):
            return "done, fetch failed", False
        return "done", True
    if row.status == "failed":
        print(
            f"{shown} failed (exit {'?' if row.exit is None else row.exit}): {_say(row.error or row.label)}"
        )
        return "failed", False
    print(f"{shown} cancelled: {label}")
    return "cancelled", False


def _watch(store, ids: list[str], *, get: bool, quiet: bool, tty: bool, notify=None, sleep=time.sleep) -> int:
    """Wait for the jobs `ids` (every unfinished one without), say how each ends, fetch what a done job made unless
    `get` is off, and post a desktop notification per end unless `quiet`. 0 when every job is done and every fetch
    worked, else 1. Ctrl-C leaves the jobs running (KeyboardInterrupt goes to the caller)."""
    post = notify if notify is not None else notifier.desktop
    keys = jobwatch.targets(store, ids)
    if not keys:
        print("no unfinished jobs to watch")
        return 0
    names = [_say(n) for n in jobwatch.job_ids(store, keys)]
    more = ", …" if len(names) > 5 else ""
    print(f"watching {len(names)} job{'' if len(names) == 1 else 's'}: {', '.join(names[:5])}{more}")
    status, ok = _Status(tty), True
    try:
        for event in jobwatch.watch(store, keys, sleep=sleep):
            status.clear()
            if isinstance(event, jobwatch.Waiting):
                status.show(event.counts)
            elif isinstance(event, jobwatch.Reach):
                if event.ok:
                    print(f"{_say(event.peer)} is answering again")
                else:
                    print(f"{_say(event.peer)} can't be reached: {_say(event.note)}; still waiting")
            else:
                word, good = _ended(store, event.row, get=get, tty=tty)
                ok = ok and good
                if not quiet:
                    post(f"dock: {_say(event.row.id)} {word}", _say(event.row.label))
    finally:
        status.clear()
    return 0 if ok else 1


class _Echo:
    """Log bytes to stdout: decoded as they come (a character may be cut between pieces), terminal controls replaced."""

    def __init__(self) -> None:
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.open = True

    def _put(self, text: str) -> None:
        if not text or not self.open:
            return
        try:
            sys.stdout.write(uimsg.sanitize(text, newlines=True, tabs=True))
            sys.stdout.flush()
        except BrokenPipeError:  # `dock jobs log x | head`
            self.open = False
            with contextlib.suppress(OSError, ValueError):
                devnull = os.open(os.devnull, os.O_WRONLY)
                os.dup2(devnull, sys.stdout.fileno())
                os.close(devnull)

    def write(self, data: bytes) -> None:
        self._put(self.decoder.decode(data))

    def finish(self) -> None:
        self._put(self.decoder.decode(b"", final=True))


def _log(store, job_id: str, follow: bool) -> int:
    echo = _Echo()
    try:
        jobclient.follow_log(store, job_id, echo.write, follow=follow, cancelled=lambda: not echo.open)
    finally:
        echo.finish()
    return 0


def _get(store, job_id: str, to: str | None, tty: bool) -> int:
    before = jobclient.fetched_at(store, job_id)
    if before:
        print(
            f"{_say(job_id)} was already fetched {_ago(time.time() - before)} ago; new copies get -1, -2 names"
        )
    progress = _Progress(tty, "<-")
    try:
        written = jobclient.get_outputs(
            store, job_id, to=(paths.start_of(store) / to) if to else None, progress=progress
        )
    finally:
        progress.clear()
    if not written:
        print(f"{_say(job_id)} produced no output files")
    for path in written:
        print(f"wrote {_say(path)}")
    return 0


def _get_args(rest: list[str]) -> tuple[str, str | None] | None:
    """(id, folder or None) from `<id> [--to DIR]` with the option on either side of the id, also `--to=DIR`."""
    ids, to, items = [], None, list(rest)
    while items:
        word = items.pop(0)
        if word == "--to" or word.startswith("--to="):
            value = word.partition("=")[2] if "=" in word else (items.pop(0) if items else "")
            if to is not None or not value:
                return None
            to = value
        elif word.startswith("-"):
            return None
        else:
            ids.append(word)
    return (ids[0], to) if len(ids) == 1 else None


def _cancel(store, job_id: str) -> int:
    status = jobclient.cancel(store, job_id)
    shown = _say(job_id)
    if status == "cancelled":
        print(f"{shown}: cancelled")
    elif status == "running":
        print(f"{shown}: stopping (it is cancelled once the process has ended)")
    else:
        print(f"{shown}: already {_say(status)}, nothing to cancel")
    return 0


_RETRY = {
    "resume": "resume; the steps that finished are reused if its run is still there when the job starts",
    "fresh": "fresh; every step runs again",
    "command": "command; it runs again from the start",
}


def _retry(store, job_id: str, fresh: bool) -> int:
    mode = jobclient.retry(store, job_id, fresh=fresh)
    print(f"retrying {_say(job_id)} ({_RETRY[mode]})")
    return 0


def cmd_jobs(store, argv: list[str], *, verbose: bool = False, tty: bool | None = None, ask=None) -> int:
    """`tty` (default: whether stderr is a terminal) decides whether progress is shown and a flow is asked about;
    `ask` replaces the terminal's answer (tests)."""
    on_tty = sys.stderr.isatty() if tty is None else tty
    sub, rest = (argv[0], argv[1:]) if argv else ("list", [])
    try:
        if sub == "list" and not rest:
            return _list(store)
        if sub == "send":
            return _send(store, rest, on_tty, ask)
        if sub == "watch":
            flags = [w for w in rest if w in ("--no-get", "--quiet")]
            ids = [w for w in rest if w not in flags]
            if not any(w.startswith("-") for w in ids):
                return _watch(store, ids, get="--no-get" not in flags, quiet="--quiet" in flags, tty=on_tty)
        if sub in ("-h", "--help") and not rest:
            print(USAGE.rstrip())
            return 0
        if sub == "log" and 1 <= len(rest) <= 2 and rest.count("--follow") <= 1:
            ids = [w for w in rest if w != "--follow"]
            if len(ids) == 1 and not ids[0].startswith("-"):
                return _log(store, ids[0], "--follow" in rest)
        if sub == "get":
            parsed_get = _get_args(rest)
            if parsed_get is not None:
                return _get(store, *parsed_get, on_tty)
        if sub == "retry":
            ids = [w for w in rest if w != "--fresh"]
            if len(rest) - len(ids) <= 1 and len(ids) == 1 and not ids[0].startswith("-"):
                return _retry(store, ids[0], len(rest) != len(ids))
        if sub in ("cancel", "rm") and rest and not rest[0].startswith("-"):
            if sub == "cancel" and len(rest) == 1:
                return _cancel(store, rest[0])
            if sub == "rm" and rest[1:] in ([], ["--force"]):
                jobclient.remove(store, rest[0], force=len(rest) == 2)
                print(f"removed {_say(rest[0])}")
                return 0
    except JobError as e:
        _err(f"dock: jobs: {_say(e)}")
        return 1
    except KeyboardInterrupt:
        _err("")
        return 130
    except OSError as e:
        _err(f"dock: jobs: {_say(e.strerror or e)}")
        return 1
    _err(USAGE.rstrip())
    return 2
