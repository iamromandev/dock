"""dock schedule add|list|rm|on|off: queue a command or flow at a set time or on a repeat.

`dock schedule check` is what the launchd agent runs every minute. It is not in the usage text."""

from __future__ import annotations

import contextlib
import os
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime

from hostkit import timing, uimsg
from hostkit.launchd import INTERVAL, Agent, AgentError, split_env
from hostkit.manifest import Manifest, ManifestError
from hostkit.queue import Job, Queue
from hostkit.schedule import Schedule, Schedules

from src.commands import queue as queue_cmd

USAGE = """\
usage: dock schedule add (--at HH:MM | --daily HH:MM | --weekly DAYS HH:MM | --every N{m,h,d})
                         [--retries N] <command> [args...]
       dock schedule add <timing> [--yes] [--retries N] flow run [--keep] <file|template> [name=value...]
       dock schedule list
       dock schedule rm <id>
       dock schedule on | off
"""

LLM_ID = "dev.dock.llm"
LOOK_FOR = 60.0  # seconds a check waits for the folders of new schedules (macOS may be asking the user)


def _err(text: str) -> None:
    print(text, file=sys.stderr)


def _usage() -> int:
    _err(USAGE.rstrip())
    return 2


def when(stamp: float) -> str:
    return datetime.fromtimestamp(stamp).strftime("%a %d %b %H:%M")


def _unsaved_env(store, manifests: list[Manifest]) -> int | None:
    """1 when a plugin that would run declares a variable that is set here but that scheduled runs would not have."""
    if any("llm" in m.permissions for m in manifests) and all(m.id != LLM_ID for m in manifests):
        try:
            manifests = [*manifests, store.get(LLM_ID)]
        except ManifestError:  # not installed: the run says so itself
            pass
    saved, _ = split_env(os.environ)
    names = sorted({n for m in manifests for n in m.env if n in os.environ and n not in saved})
    if not names:
        return None
    _err(
        f"dock: schedule: {uimsg.sanitize(', '.join(names))}: set in this shell, but dock does not save it for "
        "scheduled runs; unset it to schedule this"
    )
    return 1


def _add(store, args: list[str], interactive: bool | None, ask, now: float | None) -> int:
    try:
        spec, args = timing.parse(args)
    except ValueError as e:
        _err(f"dock: schedule: {uimsg.sanitize(str(e))}")
        return 2
    options = queue_cmd._leading_options(args)
    if options is None:
        return _usage()
    yes, retries, args = options
    if not args or args[0] in timing.FLAGS:  # a second timing after --yes or --retries
        return _usage()
    p = queue_cmd.prepare_job(
        store,
        args,
        yes=yes,
        retries=retries or 0,
        interactive=interactive,
        ask=ask,
        name="schedule",
        question="Schedule this flow? [y/N] ",
        declined="not scheduled",
        check=lambda manifests: _unsaved_env(store, manifests),
    )
    if isinstance(p, int):
        return p
    schedules = Schedules(store.home)
    now = time.time() if now is None else now  # after the approval, however long it took
    s = schedules.add(
        spec,
        p.args,
        p.cwd,
        p.in_dir,
        p.out_dir,
        now=now,
        kind=p.kind,
        grants=p.grants,
        label=p.label,
        retries=p.retries,
        snapshot=p.snapshot,
    )
    retried = f" (retries {s.retries})" if s.retries else ""
    print(f"scheduled {s.id}: {shown(s)}{retried}")
    print(f"next run: {when(timing.next_after(s.timing, s.since, s.created))}")
    if not schedules.agent().on:
        print("the agent is off: run dock schedule on")
    return 0


def shown(s: Schedule | Job) -> str:
    return uimsg.sanitize(s.label if s.label is not None else " ".join(s.args))


def _jobs(store) -> list[Job]:
    """The queue's jobs; a home without a queue stays as it is."""
    return Queue(store.home).jobs() if (store.home / "queue" / "jobs").is_dir() else []


def _result(s: Schedule, jobs: list[Job]) -> str:
    """The last turn: the live status of the newest job when it is still there, else what was recorded."""
    last = s.last or {}
    if last.get("kind") == "skipped":
        return "skipped"
    newest = max((j for j in jobs if j.schedule == s.id), key=lambda j: j.id, default=None)
    if newest is not None and newest.id >= last.get("job", 0):
        return f"job {newest.id} {uimsg.sanitize(newest.status)}"
    return f"job {last['job']} {last['status']}" if last else "never run"


def next_run(s: Schedule, on: bool, now: float) -> float | None:
    """When the schedule runs next, as `list` and `status` show it; None for a missed --at. While the agent is off,
    times that pass never run; while it is on, a passed one is about to."""
    if s.missed or (not on and s.timing.kind == "at" and timing.next_after(s.timing, s.since, s.created) <= now):
        return None
    return timing.next_after(s.timing, s.since if on else max(s.since, now), s.created)


def installed(schedules: Schedules, agent: Agent) -> bool:
    """Whether there is an agent to speak of: on, its plist left behind, or a state that cannot be read."""
    return schedules.agent().on or schedules.agent_damaged() or agent.plist.exists()


def _list(store, now: float | None) -> int:
    schedules = Schedules(store.home)
    on = schedules.agent().on
    print(f"agent: {'on' if on else 'off'}")
    everything = schedules.all()
    if not everything:
        print("no schedules")
        return 0
    now = time.time() if now is None else now
    jobs = _jobs(store)
    for s in everything:
        at = next_run(s, on, now)
        due = "-" if at is None else when(at)
        result = "missed" if at is None else _result(s, jobs)
        print(f"{s.id:>2}  {timing.describe(s.timing):<17}  {shown(s):<28}  next {due:<16}  {result}")
    return 0


def _rm(store, text: str) -> int:
    if not (text.isascii() and text.isdigit() and len(text) <= 9 and int(text) > 0):
        return _usage()
    id = int(text)
    if not Schedules(store.home).remove(id):
        _err(f"dock: schedule: no schedule {id}")
        return 1
    print(f"removed schedule {id}")
    for j in _jobs(store):  # read after the removal: a check adds no job for it any more
        if j.schedule == id and j.status in ("queued", "running"):
            print(f"job {j.id} is {j.status} and keeps going")
    return 0


def _names(names: Iterable[str]) -> str:
    return uimsg.sanitize(", ".join(sorted(names)))


def _on(store, agent: Agent) -> int:
    exe = queue_cmd.dock_exe()
    if exe is None:
        _err("dock: schedule: cannot find the dock executable")
        return 1
    saved, left_out = split_env(os.environ)
    try:
        agent.on(os.path.abspath(exe), saved)
    except (AgentError, OSError) as e:
        _err(f"dock: schedule: {uimsg.sanitize(str(e))}")
        return 1
    print("the agent is on")
    print(f"saved settings: {_names({*saved, 'DOCK_HOME'})}")  # names only, never a value
    if left_out:
        print(f"not saved, may hold a secret: {_names(left_out)}")
    return 0


def _cancelled(q: Queue) -> dict[int, Job]:
    """The scheduled jobs that were stopped while they ran."""
    return {
        j.id: j
        for j in q.jobs()
        if j.schedule is not None and j.status == "cancelled" and j.started is not None
    }


def _off(store, agent: Agent) -> int:
    Schedules(store.home).switch_off()  # first: a check still running adds no more jobs
    q = Queue(store.home) if (store.home / "queue").is_dir() else None
    # whether or not a runner is seen now: a check may be about to start one
    before = _cancelled(q) if q is not None else {}
    try:  # only the agent's own runner is stopped: a job of the user's `queue run` goes on
        agent.off()
    except (AgentError, OSError) as e:
        _err(f"dock: schedule: {uimsg.sanitize(str(e))}")
        return 1
    print("the agent is off")
    if q is None and (store.home / "queue").is_dir():
        q = Queue(store.home)  # made meanwhile by a check
    if q is None:
        return 0
    if not agent.wait_while(q.scheduled_runner):
        _err("dock: schedule: a runner of scheduled jobs is still at work; see dock queue list")
    for id, j in _cancelled(q).items():
        if id not in before:
            print(f"job {id} was running and is now cancelled: {shown(j)}")
    for j in q.jobs():
        if j.schedule is not None and j.status == "queued":
            print(f"job {j.id} stays queued; dock queue run or the next dock schedule on runs it: {shown(j)}")
    return 0


def _logged(step: Callable[[], object]) -> None:
    """Run one step of a check; an error goes to the agent's log (stderr) and the check goes on."""
    try:
        step()
    except Exception as e:
        _err(f"dock: schedule: {uimsg.sanitize(f'{type(e).__name__}: {e}')}")


def _look(schedules: Schedules, seconds: float, stop: threading.Event) -> None:
    """Open the folders of each schedule not looked at yet, once: macOS asks about a protected folder on first use, and
    the user is still there about a minute after `schedule add`. Best effort, `seconds` for all of them. No longer
    waited for once `stop` is set: the next check then looks again."""
    new = [s for s in schedules.all() if not s.looked]
    if not new:
        return

    def look() -> None:
        signal.pthread_sigmask(signal.SIG_BLOCK, queue_cmd._STOPS)  # it may outlive the wait: see _ticking
        for folder in dict.fromkeys(f for s in new for f in (s.cwd, s.in_dir, s.out_dir) if f):
            try:
                os.listdir(folder)
            except OSError as e:
                _err(f"dock: schedule: {uimsg.sanitize(folder)}: {e.strerror or e}")

    thread = threading.Thread(target=look, daemon=True)  # a stuck one ends with the process
    thread.start()
    end = time.monotonic() + seconds
    while thread.is_alive() and (left := end - time.monotonic()) > 0:
        if stop.is_set():
            return
        thread.join(min(left, 0.1))
    if thread.is_alive():
        _err(f"dock: schedule: no answer in {seconds:g} s while opening the folders of new schedules")
    for s in new:
        schedules.mark_looked(s.id)


def _wait(stop: threading.Event) -> bool:
    return stop.wait(INTERVAL)


@contextlib.contextmanager
def _ticking(tick: Callable[[threading.Event], None], wait: Callable[[threading.Event], bool]) -> Iterator[None]:
    """Call `tick` in a thread each time `wait` returns False, until the block ends (`wait` returns True once its event
    is set, and `tick` should not take long after that). The thread is gone when this returns."""
    stop = threading.Event()

    def loop() -> None:
        # never this thread: a stop signal must reach the runner in the main one, which may be holding it back
        signal.pthread_sigmask(signal.SIG_BLOCK, queue_cmd._STOPS)
        while not wait(stop):
            tick(stop)

    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def check(
    store,
    *,
    runner: queue_cmd.Runner | None = None,
    exe: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
    notify=None,
    clock: Callable[[], float] = time.time,
    wait: Callable[[threading.Event], bool] = _wait,
    look_for: float = LOOK_FOR,
) -> int:
    """One check of the agent: add a job for each due schedule, then run the scheduled jobs unless another runner has
    the queue. While they run, due schedules are still added every minute (launchd starts no second check meanwhile):
    a job longer than its interval skips turns instead of running back to back.

    A kill at any point is safe: `enqueue_due` finds the job of an unsaved turn again. The keywords replace the queue's
    seams, the clock and the ticker's wait (tests)."""
    schedules = Schedules(store.home)
    if not schedules.agent().on:
        return 0
    agent = Agent(store.home)
    _logged(agent.trim_log)
    try:
        os.environ.update(agent.saved_env())
    except AgentError as e:
        _err(f"dock: schedule: {e}")
        return 1
    time.tzset()  # a saved TZ counts for the due times too
    q = Queue(store.home)

    def beat() -> None:
        agent.trim_log()
        schedules.checked(clock())

    def add_due() -> None:
        schedules.enqueue_due(q, clock())

    def tick(stop: threading.Event) -> None:
        _logged(beat)
        _logged(lambda: _look(schedules, look_for, stop))  # no lock held: macOS may be asking the user
        _logged(add_due)

    def before_finish() -> None:  # the job still counts as running: a turn due since the last tick is skipped
        _logged(add_due)

    tick(threading.Event())
    if not any(j.schedule is not None and j.status in ("queued", "running") for j in q.jobs()):
        return 0
    with _ticking(tick, wait):
        return queue_cmd._run(
            store, runner, exe, False, sleep=sleep, notify=notify, scheduled=True, before_finish=before_finish
        )


def cmd_schedule(
    store,
    args: list[str],
    *,
    interactive: bool | None = None,
    ask=None,
    now: float | None = None,
    agent: Agent | None = None,
) -> int:
    """`interactive` and `ask` replace the terminal for a flow's approval, `now` the clock, `agent` launchd (tests)."""
    if args[:1] == ["add"]:
        return _add(store, args[1:], interactive, ask, now)
    if args == ["list"]:
        return _list(store, now)
    if len(args) == 2 and args[0] == "rm":
        return _rm(store, args[1])
    if args == ["on"]:
        return _on(store, agent or Agent(store.home))
    if args == ["off"]:
        return _off(store, agent or Agent(store.home))
    if args == ["check"]:
        return check(store)
    return _usage()
