"""dock queue add|list|run: a persistent queue of dock commands, run one at a time by a foreground runner."""

from __future__ import annotations

import contextlib
import os
import queue as stdqueue
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol, TextIO

from hostkit import flow, flowruns, pidstart, uimsg
from hostkit import notify as notifier
from hostkit.inputs import UsageError, parse_for
from hostkit.manifest import Manifest, ManifestError
from hostkit.queue import MAX_RETRIES, Job, LockHeld, Queue
from hostkit.schedule import Schedules

from src.commands import flow as flow_cmd
from src.config import paths

USAGE = """\
usage: dock queue add [--retries N] <command> [args...]
       dock queue add [--yes] [--retries N] flow run [--keep] <file|template> [name=value...]
       dock queue list
       dock queue run [--watch] [--quiet]
       dock queue cancel <id>
       dock queue retry [--fresh] <id>
       dock queue clear
"""

# Every name main() handles before the plugin lookup (a test checks main.py against it): these cannot be queued.
BUILTINS = ("help", "-h", "--help", "version", "--version", "-v", "--verbose", "search", "shell", "serve",
            "plugin", "server", "do", "queue", "schedule", "flow", "mesh", "jobs", "host", "status", "doctor",
            "clean")
KILL_AFTER = 5.0  # seconds between SIGTERM and SIGKILL of a child
INT_GRACE = 10.0  # seconds a child gets after Ctrl-C to clean up and exit on its own
POLL = 2.0  # seconds between looks at an empty queue under --watch
RETRY_WAIT = 30.0  # seconds before a job that runs ahead (an automatic retry) is claimed


class Runner(Protocol):
    """Runs argv in cwd, each output line to emit, the pid to on_start; `env` is added to the environment (only a
    flow job passes it)."""

    def __call__(self, argv: list[str], cwd: str, emit: Callable[[str], None], on_start: Callable[[int], None],
                 env: dict[str, str] | None = None) -> int: ...


DRAIN = 0.5  # seconds the output is still read after the child exited (a grandchild may hold the pipe open)
_STOPS = {signal.SIGINT, signal.SIGTERM, signal.SIGHUP}


class Stopped(KeyboardInterrupt):
    """SIGTERM or SIGHUP of the runner: handled like Ctrl-C, but the child did not get a signal from the terminal."""

    def __init__(self, signum: int):
        super().__init__(signum)
        self.signum = signum


def _stopped(signum: int, frame: object) -> None:
    raise Stopped(signum)


@contextlib.contextmanager
def _held() -> Iterator[None]:
    """SIGINT, SIGTERM and SIGHUP wait until the block is done (main thread only; the reader threads block them
    for good, so they always reach this thread): what it writes is never cut short."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    blocked = signal.pthread_sigmask(signal.SIG_BLOCK, _STOPS)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, blocked)


def _on_terminal() -> bool:
    """Whether a Ctrl-C of the runner reached the child too: on a terminal it goes to the whole foreground group.
    (A `kill -INT` of the runner alone on a terminal is not told apart: that child gets SIGTERM after INT_GRACE.)"""
    try:
        return os.isatty(0)
    except OSError:
        return False


def _err(text: str) -> None:
    print(text, file=sys.stderr)


def dock_exe() -> str | None:
    me = os.path.abspath(sys.argv[0]) if sys.argv and sys.argv[0] else ""
    return me if me and os.path.exists(me) else shutil.which("dock")


def _read(stream: TextIO, lines: stdqueue.Queue[str | None]) -> None:
    try:
        signal.pthread_sigmask(signal.SIG_BLOCK, _STOPS)  # never this thread: _held must be able to hold them
        for line in stream:
            lines.put(line)
    except (OSError, ValueError):  # closed under us after the child was stopped
        pass
    finally:
        lines.put(None)


def _pump(lines: stdqueue.Queue[str | None], emit: Callable[[str], None], until: float | None = None,
          proc: subprocess.Popen | None = None) -> bool:
    """Give lines to emit until the end of the output (True) or the `until` monotonic time (False). With `proc`,
    once it has exited the output is read DRAIN seconds more at most: a grandchild may hold the pipe for long."""
    while until is None or time.monotonic() < until:
        try:
            line = lines.get(timeout=0.1)  # a timed wait: a signal is handled within 0.1 s on every platform
        except stdqueue.Empty:
            if proc is not None and proc.poll() is not None:
                drained = time.monotonic() + DRAIN
                until, proc = (drained if until is None else min(until, drained)), None
            continue
        if line is None:
            return True
        emit(line)
    return False


def _stop_child(proc: subprocess.Popen) -> None:
    """SIGTERM, KILL_AFTER seconds, SIGKILL; the kill and the reaping happen even if an interrupt arrives."""
    if proc.poll() is not None:
        return
    try:
        with contextlib.suppress(OSError):
            proc.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(KILL_AFTER)
    finally:
        blocked = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM, signal.SIGHUP})
        try:
            if proc.poll() is None:
                with contextlib.suppress(OSError):
                    proc.kill()
            proc.wait()
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, blocked)


def subprocess_runner(argv: list[str], cwd: str, emit: Callable[[str], None], on_start: Callable[[int], None],
                      env: dict[str, str] | None = None) -> int:
    """Run argv with stdout and stderr merged and stdin closed, each line given to emit, the pid to on_start.

    On Ctrl-C the child gets INT_GRACE seconds to clean up and exit, its output still read; it is sent a SIGINT
    first unless the terminal gave it one already (a Ctrl-C on a terminal: a second one would cut a dock child's
    cleanup short), so also on Stopped (SIGTERM/SIGHUP of the runner) and on a Ctrl-C without a terminal. Then
    SIGTERM, KILL_AFTER seconds, SIGKILL. Whatever happens (a second Ctrl-C, an error in emit) the child is stopped
    and reaped before this returns or raises."""
    proc = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, errors="replace",
                            env={**os.environ, **env} if env else None)
    reader: threading.Thread | None = None
    try:
        assert proc.stdout is not None
        lines: stdqueue.Queue[str | None] = stdqueue.Queue()
        reader = threading.Thread(target=_read, args=(proc.stdout, lines), daemon=True)
        reader.start()
        on_start(proc.pid)
        try:
            _pump(lines, emit, proc=proc)
            return proc.wait()
        except KeyboardInterrupt as e:
            if isinstance(e, Stopped) or not _on_terminal():
                with contextlib.suppress(OSError):
                    proc.send_signal(signal.SIGINT)
            end = time.monotonic() + INT_GRACE
            if _pump(lines, emit, end, proc=proc):
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(max(0.0, end - time.monotonic()))
            raise
    finally:
        _stop_child(proc)
        if reader is not None:
            reader.join(1)
        if (reader is None or not reader.is_alive()) and proc.stdout is not None:
            proc.stdout.close()  # not while a grandchild still holds the pipe: the daemon thread reads it


class _Echo:
    """The terminal side of a run: output with terminal controls replaced; silent once stdout is closed."""

    def __init__(self) -> None:
        self.ok = True

    def write(self, text: str) -> None:
        if not self.ok:
            return
        try:
            sys.stdout.write(uimsg.sanitize(text, newlines=True, tabs=True))
            sys.stdout.flush()
        except BrokenPipeError:  # `dock queue run | head`: the job goes on into its log
            self.ok = False
            with contextlib.suppress(OSError, ValueError):  # so the exit does not complain about the pipe
                devnull = os.open(os.devnull, os.O_WRONLY)
                os.dup2(devnull, sys.stdout.fileno())
                os.close(devnull)


def _took(seconds: float) -> str:
    s = max(0, int(seconds))
    for size, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if s >= size:
            return f"{s // size}{unit}"
    return f"{s}s"


class _Ends:
    """What happens when a job ends: its end line (terminal and log) and the done/failed tally."""

    def __init__(self, q: Queue, echo: _Echo, *, quiet: bool = False, notify=None) -> None:
        self.q = q
        self.echo = echo
        self.quiet = quiet
        self.notify = notify
        self.done = self.failed = 0
        self.announced: set[int] = set()  # retry jobs whose wait an end line already named

    def job(self, job: Job, status: str, code: int | None, reason: str | None, logged: bool,
            retry: tuple[int, int, int] | None = None) -> None:
        """`retry=(new job id, attempt, retries)`: the job failed and that job retries it, so the line says so and
        nothing is counted or notified (the chain's last job does that)."""
        if status == "done":
            took = "-" if job.started is None else _took(time.time() - job.started)
            line = f"== job {job.id} done in {took}\n"
            self.done += 1
        else:
            why = uimsg.sanitize(reason or "")[:200] or "no output"
            line = f"== job {job.id} failed (exit {'?' if code is None else code}): {why}"
            if retry is None:
                self.failed += 1
            else:
                self.announced.add(retry[0])
                line += f"; retrying as job {retry[0]} ({retry[1]} of {retry[2]}) in {RETRY_WAIT:.0f}s"
            line += "\n"
        with contextlib.suppress(Exception):  # reporting never fails the job (a Ctrl-C still passes)
            self.echo.write(line)
        if logged:
            with contextlib.suppress(OSError), open(self.q.log_path(job.id), "a", encoding="utf-8") as log:
                log.write(line)
        if retry is None:
            self._post(f"dock queue: job {job.id} {status}", _shown(job))

    def _post(self, title: str, body: str) -> None:
        """Best effort: a notifier that raises must not fail the queue (it already returns False on its own errors)."""
        if self.quiet:
            return
        with contextlib.suppress(Exception):
            (self.notify or notifier.desktop)(title, body)

    def idle(self, body: str) -> None:
        """No job is left to run: one summary (with `body`) of the jobs since the last one, if there were any."""
        if self.done + self.failed:
            parts = [f"{n} {word}" for n, word in ((self.done, "done"), (self.failed, "failed")) if n]
            self._post(f"dock queue: {', '.join(parts)}", body)
        self.done = self.failed = 0


def _flag_dirs(store, resolved: bool = False) -> tuple[str | None, str | None]:
    """--in and --out as given on this command line (a [paths] default is not frozen into a command job); with
    `resolved` (a flow job) the folders in use now, wherever they come from: the ones its approval showed."""
    dirs = store.dirs
    if dirs is not None and resolved:
        return (str(dirs.in_dir) if dirs.in_dir else None), str(dirs.out_dir)
    in_dir = str(dirs.in_dir) if dirs is not None and dirs.in_source == "--in" and dirs.in_dir else None
    out_dir = str(dirs.out_dir) if dirs is not None and dirs.out_source == "--out" else None
    return in_dir, out_dir


def _shown(job: Job) -> str:
    return uimsg.sanitize(job.label if job.label is not None else " ".join(job.args))


def _marker(step: int | None) -> str:
    return f" (resume from step {step})" if step else ""


def _markers(job: Job, resume: int | None = None) -> str:
    """What follows a job's label: its schedule, its retry setting or place in a retry chain, then where a resume
    starts."""
    schedule = "" if job.schedule is None else f" (schedule {job.schedule})"
    if job.attempt:
        text = f" (retry {job.attempt} of {job.retries} of job {job.retry_of})"
    else:
        text = f" (retries {job.retries})" if job.retries else ""
    return schedule + text + _marker(resume)


def describe(job: Job) -> str:
    """A job's label (sanitized) and its markers: the text `queue list` and `dock status` show for it."""
    return f"{_shown(job)}{_markers(job, job.resume_from if job.resume else None)}"


def _leading_options(args: list[str]) -> tuple[bool, int | None, list[str]] | None:
    """`--yes`/`-y` and `--retries N`/`--retries=N` (each at most once, any order) before the command words:
    (yes, retries or None, the rest); None when --retries has no value or a bad one, or is given twice."""
    yes, retries = False, None
    while args:
        a = args[0]
        if a in ("--yes", "-y") and not yes:
            yes, args = True, args[1:]
        elif a == "--retries" or a.startswith("--retries="):
            if retries is not None:
                return None
            if a == "--retries":
                text, args = (args[1] if len(args) > 1 else ""), args[2:]
            else:
                text, args = a.partition("=")[2], args[1:]
            if len(text) != 1 or not (text.isascii() and text.isdigit()) or int(text) > MAX_RETRIES:
                return None
            retries = int(text)
        else:
            break
    return yes, retries, args


@dataclass
class Prepared:
    """What `Queue.add` takes for an accepted command or approved flow, and the manifests of the plugins it runs."""

    args: list[str]
    cwd: str
    in_dir: str | None
    out_dir: str | None
    label: str | None
    retries: int
    manifests: list[Manifest]
    kind: str = "command"
    grants: list[str] | None = None
    snapshot: str | None = None


def prepare_job(store, args: list[str], *, yes: bool, retries: int, interactive: bool | None, ask,
                name: str = "queue", question: str = "Queue this flow? [y/N] ", declined: str = "not queued",
                check: Callable[[list[Manifest]], int | None] | None = None) -> Prepared | int:
    """Everything `queue add` (and `schedule add`, as `name`) does before it saves: what to save, or the exit code.

    A command is resolved and its args parsed. A flow gets what a direct `dock flow run` does before it runs (load,
    bind, check, show the plan, ask); what was approved, the flow with its params put in (a plain flow, no
    [template] table), is the snapshot that runs, so later edits of the file or template do not count. `check` sees
    the manifests before a flow's approval is asked; an exit code from it refuses."""
    if args[:2] == ["flow", "run"]:
        plan = flow_cmd.prepare(store, "run", args[2:])
        if isinstance(plan, int):
            return plan
        manifests = [store.get(pid) for pid in dict.fromkeys(step.plugin for step in plan.f.steps)]
        if check is not None and (code := check(manifests)) is not None:
            return code
        flow_cmd.show_plan(store, plan)
        try:
            if not flow_cmd.confirm(plan.f, plan.path, paths.start_of(store), yes or plan.yes, interactive, ask,
                                    plan.params, question=question, declined=declined, save=False):
                return 1
        except KeyboardInterrupt:
            _err("")
            return 130
        keep = ["--keep"] if plan.keep else []
        # shown in list and run: the file made absolute (it says which one was approved), a template's name as given
        target = plan.rest[0] if plan.template else os.path.abspath(plan.path)
        in_dir, out_dir = _flag_dirs(store, resolved=True)
        return Prepared(["flow", "run", *keep], str(paths.start_of(store)), in_dir, out_dir,
                        " ".join(["flow", "run", *keep, target, *plan.rest[1:]]), retries, manifests,
                        kind="flow", grants=flow.grants_summary(plan.f, store),
                        snapshot=flow.to_toml(flow.bind(plan.f, plan.params)))
    if yes:
        _err(f"dock: {name}: --yes is only for flows")
        return 2
    if args[0] in BUILTINS or args[0].startswith("-"):
        done = "queued" if name == "queue" else "scheduled"
        _err(f"dock: {name}: '{uimsg.sanitize(args[0])}' cannot be {done}")
        return 2
    command = args[0]
    try:
        manifest, command = store.resolve(args[0])
        parse_for(manifest, command, args[1:])
    except ManifestError as e:
        _err(f"dock: {e}")
        return 1
    except UsageError as e:
        _err(f"dock: {command}: {e}")
        return 2
    if check is not None and (code := check([manifest])) is not None:
        return code
    in_dir, out_dir = _flag_dirs(store)
    return Prepared(args, str(paths.start_of(store)), in_dir, out_dir, None, retries, [manifest])


def _add(store, args: list[str], interactive: bool | None = None, ask=None) -> int:
    options = _leading_options(args)
    if options is None:
        _err(USAGE.rstrip())
        return 2
    yes, retries, args = options
    if not args:
        _err(USAGE.rstrip())
        return 2
    p = prepare_job(store, args, yes=yes, retries=retries or 0, interactive=interactive, ask=ask)
    if isinstance(p, int):
        return p
    job = Queue(store.home).add(p.args, p.cwd, p.in_dir, p.out_dir, kind=p.kind, grants=p.grants,
                                snapshot=p.snapshot, label=p.label, retries=p.retries)
    label = p.label if p.label is not None else " ".join(p.args)
    print(f"queued {job.id}: {uimsg.sanitize(label)}{_markers(job)}")
    return 0


def _job_id(text: str) -> int | None:
    return int(text) if text.isascii() and text.isdigit() and int(text) > 0 else None


def _cancel(store, job_id: int) -> int:
    q = Queue(store.home)
    with _held():
        job = q.cancel(job_id)
        if job is not None and job.status == "queued":
            _record(q, job, "cancelled")
    if job is None:
        _err(f"dock: queue: no job {job_id}")
        return 1
    if job.status != "queued":
        hint = "; stop it with Ctrl-C in the runner" if job.status == "running" else ""
        _err(f"dock: queue: job {job_id} is {uimsg.sanitize(job.status)}, only a queued job can be cancelled{hint}")
        return 1
    print(f"cancelled {job_id}")
    return 0


def _retry(store, job_id: int, fresh: bool = False) -> int:
    q = Queue(store.home)
    new, why = q.retry(job_id, fresh=fresh, check=lambda old: _run_check(q, store, old))
    if new is None:
        old = next((j for j in q.jobs() if j.id == job_id), None)
        if old is None:
            _err(f"dock: queue: no job {job_id}")
        else:
            _err(f"dock: queue: job {job_id} is {uimsg.sanitize(old.status)}, only a failed or cancelled job can be retried")
        return 1
    if why:
        print(f"starting over: {uimsg.sanitize(why)}")
    print(f"queued {new.id}: {_shown(new)}{_markers(new, new.resume_from if new.resume else None)}")
    return 0


def _clear(store) -> int:
    n = Queue(store.home).clear()
    print(f"cleared {n} job{'s' if n != 1 else ''}")
    return 0


def _list(store) -> int:
    jobs = Queue(store.home).jobs()
    if not jobs:
        print("queue empty")
        return 0
    for j in jobs:
        code = "-" if j.exit is None else str(j.exit)
        print(f"{j.id:<6}{uimsg.sanitize(j.status):<11}{code:<5}{describe(j)}")
    return 0


def _open_log(q: Queue, job_id: int) -> TextIO:
    """The job's log, 0600 from the start; a requeued job's earlier output is kept above a separator."""
    fd = os.open(q.log_path(job_id), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    log = os.fdopen(fd, "a", encoding="utf-8", errors="replace")
    if os.fstat(fd).st_size:
        log.write("== retry after crash\n")
    return log


def _run_job(q: Queue, job: Job, runner: Runner, exe: str, echo: _Echo, verbose: bool,
             resume: int | None = None, note: str | None = None) -> tuple[int, str]:
    """Run one claimed job: its exit code and its last line of output (_next records how it ended). `resume` is the
    step a flow job resumes its kept run at (`dock flow resume`: no --in/--out, the run keeps its own folders)."""
    args = job.args
    env = None
    if job.kind == "flow":  # re-checked against the approval just before: the runner approves it for the user
        args = [*args[:2], "--yes", *args[2:]]
        env = {"DOCK_RUN_NAME": job.run} if job.run is not None and resume is None else None
    if resume is not None and job.run is not None:
        argv = [exe, *(["-v"] if verbose else []), "flow", "resume", "--yes", job.run]
    else:
        argv = [exe, *(["-v"] if verbose else []), *(["--in", job.in_dir] if job.in_dir else []),
                *(["--out", job.out_dir] if job.out_dir else []), *args]
    last = ""
    echo.write(f"== job {job.id}: {_shown(job)}{_markers(job, resume)}\n")
    with _open_log(q, job.id) as log:

        def emit(line: str) -> None:
            nonlocal last
            echo.write(line)
            log.write(line)  # raw: the log is the full record, private to the user
            log.flush()
            if line.strip():
                last = line.strip()

        def started(pid: int) -> None:  # with its start time: a later runner stops only this very process
            q.update(job.id, pid=pid, lstart=pidstart.fingerprint(pid))

        if note:
            emit(note + "\n")
        code = runner(argv, job.cwd, emit, started, **({"env": env} if env else {}))
    return code, last


def _record(q: Queue, job: Job, status: str) -> None:
    """Keep a scheduled job's result with its schedule (`schedule list` shows it after the job is cleared). Called with
    no queue lock held: the schedules lock is always taken first."""
    if job.schedule is not None:
        with contextlib.suppress(Exception):  # recording never fails or changes the job
            Schedules(q.root.parent).record_result(job.schedule, job.id, status)


def _finish(q: Queue, job_id: int, before: Callable[[], None] | None = None, **fields) -> None:
    """Record how a running job ended, with Ctrl-C, SIGTERM and SIGHUP held until it is written; a job no longer
    running (already recorded) is left as it is. `before` is called first, in the same held step, while the job still
    counts as running; it must be short and not raise."""
    with _held():
        if before is not None:
            before()
        job = q.update(job_id, only_if="running", ended=time.time(), **fields)
        if job is not None:
            _record(q, job, job.status)


def _queue_retry(q: Queue, store, job: Job) -> tuple[tuple[int, int, int] | None, str | None]:
    """Queue the automatic retry of a job that just failed with an exit code, when it has retries left: what
    `_Ends.job` takes as `retry` and why the retry starts over; (None, None) when there is none (or it cannot be
    saved: the failure is then final)."""
    if job.attempt >= job.retries:
        return None, None
    new = why = None
    with contextlib.suppress(OSError, ValueError):
        new, why = q.retry(job.id, auto=True, check=lambda old: _run_check(q, store, old))
    if new is None:
        return None, None
    return (new.id, new.attempt, new.retries), why


def _next(q: Queue, store, runner: Runner, exe: str, echo: _Echo, verbose: bool, ends: _Ends,
          sleep: Callable[[float], None] = time.sleep, scheduled: bool = False,
          before_finish: Callable[[], None] | None = None) -> bool:
    """Claim the next queued job, re-check it (a flow), run it and record how it ended; False when none is queued.
    A job that runs ahead (an automatic retry) is claimed RETRY_WAIT seconds after it was seen first in line.
    With `scheduled`, only a job a schedule added is claimed, and none once the schedule agent is off.
    `before_finish` is called when a job's child has ended, just before that is recorded (see _finish); a stop then
    waits until the job's retry is queued and its end reported too.

    No way out leaves the job `running`: a Ctrl-C (SIGTERM, SIGHUP) cancels it and is raised again, any other
    error fails it and the queue goes on."""
    job = None
    logged = False
    try:
        nxt = q.next_queued(scheduled)
        if nxt is not None and nxt.ahead:
            if nxt.id not in ends.announced:  # e.g. found after a runner restart: the end line did not say it
                echo.write(f"== waiting {RETRY_WAIT:.0f}s before retry job {nxt.id}\n")
            # claim_next below may take another job (the retry was cancelled meanwhile): harmless, it just ran
            # after a wait it did not need
            sleep(RETRY_WAIT)  # no lock held and nothing running: add, list and cancel go on, Ctrl-C ends it
        if scheduled and not Schedules(q.root.parent).agent().on:  # `schedule off` is about to stop this runner
            return False
        with _held():  # picked and marked running in one locked step: a cancel cannot slip in
            job = q.claim_next(scheduled)
        if job is None:
            return False
        reason = _recheck(store, job) if job.kind == "flow" else None
        if reason is not None:  # final: no retry (retries = attempt says so to `dock clean`)
            if job.schedule is not None:  # queueing the job again would not help the next turn
                reason = f"{reason.removesuffix(ADD_AGAIN)[:200 - len(SCHEDULE_AGAIN)]}{SCHEDULE_AGAIN}"
            _finish(q, job.id, status="failed", exit=1, error=reason[:200], retries=job.attempt)
            _err(f"dock: queue: job {job.id}: {reason}")
            ends.job(job, "failed", 1, reason, logged=False)
            return True
        try:
            job, step, note = _plan_run(q, store, job)
        except _NotStarted as e:
            error = uimsg.sanitize(str(e))[:200]
            _finish(q, job.id, status="failed", exit=1, error=error, retries=job.attempt)
            _err(f"dock: queue: job {job.id}: {error}")
            ends.job(job, "failed", 1, error, logged=False)
            return True
        logged = True
        code, last = _run_job(q, job, runner, exe, echo, verbose, step, note)
        with _held() if before_finish is not None else contextlib.nullcontext():
            if code == 0:
                _finish(q, job.id, before_finish, status="done", exit=0)
                ends.job(job, "done", 0, None, logged=True)
            else:
                _finish(q, job.id, before_finish, status="failed", exit=code, error=uimsg.sanitize(last)[:200])
                retry, why = _queue_retry(q, store, job)
                if retry is None and job.attempt < job.retries:  # no retry was queued: the failure is final
                    with _held():
                        q.update(job.id, only_if="failed", retries=job.attempt)
                ends.job(job, "failed", code, uimsg.sanitize(last) or None, logged=True, retry=retry)
                if why:
                    echo.write(f"starting over: {uimsg.sanitize(why)}\n")
    except KeyboardInterrupt:
        if job is not None:
            _finish(q, job.id, status="cancelled")
        raise
    except Exception as e:  # a gone folder, a missing exe (OSError, exit 127) or a bug: the job fails, the queue goes on
        if job is None:
            raise
        oserror = isinstance(e, OSError)
        error = e.strerror if oserror and e.strerror else f"{type(e).__name__}: {e}"
        if oserror and e.strerror and e.filename is not None:  # the folder or program that is missing or denied
            error = f"{error}: {os.fsdecode(e.filename) if isinstance(e.filename, bytes) else e.filename}"
        error = uimsg.sanitize(error)[:200]
        with _held() if before_finish is not None else contextlib.nullcontext():
            _finish(q, job.id, before_finish, status="failed", exit=127 if oserror else None, error=error,
                    retries=job.attempt)
            _err(f"dock: queue: job {job.id}: {error}")
            ends.job(job, "failed", 127 if oserror else None, error, logged=logged)
    return True


def _catch_stops() -> dict:
    """SIGTERM and SIGHUP take the Ctrl-C path while the runner runs; the old handlers, to put back."""
    if threading.current_thread() is not threading.main_thread():
        return {}
    return {s: signal.signal(s, _stopped) for s in (signal.SIGTERM, signal.SIGHUP)}


ADD_AGAIN = "; add it again"
SCHEDULE_AGAIN = "; add the schedule again"  # the same for a job of a schedule, after any reason
CHANGED = f"the flow's plugins or permissions changed since it was queued{ADD_AGAIN}"
NOT_SNAPSHOT = f"the job does not run its approved copy of the flow{ADD_AGAIN}"


def _recheck(store, job: Job) -> str | None:
    """Why a flow job must not start (it does not run its snapshot, the snapshot no longer loads or checks, or
    what it needs differs from what was approved at add time), or None when it may."""
    if job.args[-1:] != [str(Queue(store.home).snapshot_path(job.id))]:
        return NOT_SNAPSHOT
    errors: list[str] = []
    plan = flow_cmd.prepare(store, "run", job.args[2:], start=Path(job.cwd), err=errors.append)
    if isinstance(plan, int):
        return uimsg.sanitize("; ".join(e.removeprefix("dock: ") for e in errors) or "the flow cannot be loaded")
    try:
        if flow.grants_summary(plan.f, store) != job.grants:
            return CHANGED
    except ManifestError as e:
        return uimsg.sanitize(str(e))
    return None


def _run_check(q: Queue, store, job: Job) -> tuple[int | None, str | None]:
    """Whether the flow run a flow job kept can be resumed for it: the step to run first, or why not. The same flow
    (its snapshot), params and folders (the ones the job was approved with, as the child would resolve them) are
    compared with the run's record. Nothing is created or changed."""
    if job.run is None:
        return None, "its run is gone"
    if job.args[-1:] != [str(q.snapshot_path(job.id))]:
        return None, "its flow cannot be loaded"
    try:
        plan = flow_cmd.prepare(store, "run", job.args[2:], start=Path(job.cwd), err=lambda _: None)
        if isinstance(plan, int):
            return None, "its flow cannot be loaded"
        cwd = Path(job.cwd)
        in_dir = os.path.realpath(cwd / job.in_dir) if job.in_dir else None
        out_dir = os.path.realpath(cwd / job.out_dir) if job.out_dir else os.path.realpath(cwd)
        return flowruns.Runs(store.home).resumable(
            job.run, flow_text=flow.to_toml(plan.f), params=plan.params, in_dir=in_dir, out_dir=out_dir
        )
    except (ManifestError, OSError, ValueError, flow.FlowError):
        return None, "its flow cannot be loaded"


class _NotStarted(Exception):
    """A claimed job that must not start; the message is its error."""


def _plan_run(q: Queue, store, job: Job) -> tuple[Job, int | None, str | None]:
    """What a claimed flow job runs: (job, step, note). A job that resumes is checked again now (its run may have
    gone or changed while it waited) and resumes at `step`; otherwise (or when the check fails, with `note` saying
    why) it gets a new run name, stored on the job before its child starts, for the child to create the run under.
    A command job is returned as it is."""
    if job.kind != "flow":
        return job, None, None
    note = None
    if job.resume:
        step, why = _run_check(q, store, job)
        if step is not None:
            return job, step, None
        note = f"starting over: {why}"
    name = flowruns.new_name()
    try:
        q.set_run(job.id, name)
    except (OSError, flowruns.RunError) as e:  # the child must not run under a name the job does not record
        raise _NotStarted(f"cannot save the job's run name: {e.strerror or e}") from e
    return replace(job, run=name, resume=False, resume_from=None), None, note


def _run(store, runner: Runner | None, exe: str | None, verbose: bool, watch: bool = False,
         sleep: Callable[[float], None] = time.sleep, quiet: bool = False, notify=None,
         scheduled: bool = False, before_finish: Callable[[], None] | None = None) -> int:
    """Run the queued jobs in id order until none is left, then exit 0, even when some failed (their status says
    so); with `watch`, wait for more instead (polling every POLL seconds). Ctrl-C, SIGTERM and SIGHUP stop the
    child, cancel its job and exit 130 (the rest stay queued; while idle nothing is marked); 1 when another
    runner has the queue. With stdout closed the current job finishes into its log and the runner stops.

    With `scheduled` (the schedule agent) only jobs that schedules added run, and another runner having the queue is
    no error: 0, and nothing is said. It ends once the agent is off. `before_finish`: see _next.

    A SIGTERM or SIGHUP is then passed to the handler it replaced when that is a Python one (`dock shell`'s way
    out); with the default handler (`dock queue run`) the exit code stays 130."""
    q = Queue(store.home)
    exe = exe or dock_exe()
    if exe is None:
        _err("dock: queue: cannot find the dock executable")
        return 1
    echo = _Echo()
    ends = _Ends(q, echo, quiet=quiet, notify=notify)
    old = _catch_stops()
    stopped: int | None = None
    try:
        with q.lock(scheduled):
            q.requeue_orphans()
            idle = False
            while echo.ok:
                if _next(q, store, runner or subprocess_runner, exe, echo, verbose, ends, sleep, scheduled,
                         before_finish):
                    idle = False
                    continue
                if not watch:
                    ends.idle("scheduled jobs finished" if scheduled else "queue empty")
                    break
                if not idle:
                    echo.write("queue empty, waiting (Ctrl-C to stop)\n")
                    ends.idle("queue empty, waiting")
                    idle = True
                sleep(POLL)
                q.requeue_orphans()  # one left by a dead runner that could not be checked before
    except LockHeld as e:
        if scheduled:
            return 0
        if e.scheduled:
            _err(f"dock: queue: scheduled jobs are running (pid {e.pid}); try again when they are done")
        else:
            _err(f"dock: queue: already running (pid {e.pid})")
        return 1
    except KeyboardInterrupt as e:
        if isinstance(e, Stopped):
            stopped = e.signum
        return 130
    finally:
        for s, h in old.items():
            signal.signal(s, h if h is not None else signal.SIG_DFL)
        handler = old.get(stopped) if stopped is not None else None
        if stopped is not None and callable(handler):
            handler(stopped, None)
    return 0


def cmd_queue(store, args: list[str], runner: Runner | None = None, exe: str | None = None,
              verbose: bool = False, interactive: bool | None = None, ask=None,
              sleep: Callable[[float], None] = time.sleep, notify=None) -> int:
    """`runner`, `exe`, `sleep` and `notify` replace the subprocess, the dock executable, the idle wait and the
    desktop notifier (tests);
    `interactive` and `ask` replace the terminal for a flow's approval."""
    sub = args[0] if args else ""
    if sub == "add":
        return _add(store, args[1:], interactive, ask)
    if sub == "list" and len(args) == 1:
        return _list(store)
    if sub == "clear" and len(args) == 1:
        return _clear(store)
    if sub == "run" and len(set(args[1:])) == len(args) - 1 and set(args[1:]) <= {"--watch", "--quiet"}:
        return _run(store, runner, exe, verbose, watch="--watch" in args, sleep=sleep, quiet="--quiet" in args,
                    notify=notify)
    if sub == "cancel" and len(args) == 2 and (job_id := _job_id(args[1])) is not None:
        return _cancel(store, job_id)
    if sub == "retry":
        ids = [a for a in args[1:] if a != "--fresh"]
        fresh = len(args) - 1 - len(ids)  # how many --fresh were given: at most one
        if fresh <= 1 and len(ids) == 1 and (job_id := _job_id(ids[0])) is not None:
            return _retry(store, job_id, fresh=bool(fresh))
    _err(USAGE.rstrip())
    return 2
