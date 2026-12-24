"""Background tasks (`/bg`): one hostkit Session per task, each on a daemon worker thread.

A task does not draw. `TaskUI` is only a model of what the task showed (finished lines, areas, a question), kept
under the terminal lock; the `Dock` draws it with the input box, and `Tasks.take_lines` hands over the finished lines
to be printed above the box. A task that asks a question waits until the user answers it with `/fg <id>`.
"""

from __future__ import annotations

import itertools
import threading
import time
from collections.abc import Callable

from hostkit import threads, uimsg

from src.terminal.textwidth import cut
from src.ui import pick as picking
from src.ui.areas import Areas, plain_lines

MAX_TASKS = 4
KEEP_FINISHED = 20     # finished tasks `/tasks` still lists
MAX_PENDING = 500      # finished lines a task keeps for the box; the oldest go first
PARTIAL_MAX = 65_536   # unfinished output past this becomes a line
LATEST_COLS = 40       # the latest line in the status bar is cut to this
ACTIVE = ("running", "needs input")
_stamps = itertools.count(1)  # which task spoke last


class TooMany(Exception):
    """MAX_TASKS tasks are running already."""


class Task:
    def __init__(self, id: int, line: str):
        self.id, self.line = id, line
        self.state = "running"  # running | needs input | done | failed (exit N) | cancelled
        self.started = time.monotonic()
        self.ended: float | None = None
        self.cancel_requested = False
        self.ui: TaskUI | None = None
        self.session: object = None
        self.thread: threading.Thread | None = None

    def active(self) -> bool:
        return self.state in ACTIVE

    def elapsed(self) -> float:
        return (self.ended if self.ended is not None else time.monotonic()) - self.started


Lines = list[str]  # for annotations inside Tasks, where `list` is a method
Tasklist = list[Task]


class TaskUI:
    """What a plugin of a background task sends (the handlers of a UI) as a model. Handlers run on the task's worker
    thread; everything is changed under `term.lock`, and `on_change` is called after it is released."""

    def __init__(self, term, task: Task, on_change: Callable[[], None], verbose: bool = False):
        self._term, self._task, self._on_change, self._verbose = term, task, on_change, verbose
        self.lines: list[str] = []   # finished lines, `[id] ` first, until Tasks.take_lines hands them over
        self._dropped = 0            # the oldest lines MAX_PENDING pushed out meanwhile
        self.latest = ""             # the last thing it said
        self.stamp = 0
        self.question: dict | None = None  # {"method": "prompt_user" | "form" | "pick", "params": ...} while it waits
        self.cancel_session: Callable[[], None] | None = None
        self._areas = Areas()
        self._partial = ""
        self._reply: dict | None = None
        self._answered = threading.Event()
        self._cancelled = False

    # the model -------------------------------------------------------------------------
    def _emit(self, text: str) -> None:
        """Whole lines of already sanitised text; the lock is held."""
        for line in text.split("\n"):
            self.lines.append(f"[{self._task.id}] {line}")
            if line.strip():
                self.latest, self.stamp = line, next(_stamps)
        self._trim()

    def _trim(self) -> None:
        extra = len(self.lines) - MAX_PENDING
        if extra > 0:
            del self.lines[:extra]
            self._dropped += extra

    def take(self) -> list[str]:
        """The finished lines, once; a first line says how many were dropped. The lock is held."""
        lines, dropped = self.lines, self._dropped
        self.lines, self._dropped = [], 0
        if dropped:
            lines = [f"[{self._task.id}] … {dropped} line{'s' if dropped != 1 else ''} dropped", *lines]
        return lines

    def finish_line(self, text: str) -> None:
        with self._term.lock:
            self.lines.append(f"[{self._task.id}] {text}")
            self._trim()
        self._on_change()

    def area_text(self) -> list[str]:
        with self._term.lock:
            return [line for area in self._areas.items() for line in plain_lines(area)]

    # the run ---------------------------------------------------------------------------
    def begin(self) -> None:
        with self._term.lock:
            self._areas, self._partial = Areas(), ""
            cancelled = self._cancelled
        if cancelled and self.cancel_session is not None:
            self.cancel_session()  # a cancel from before the session began its run was dropped: say it again

    def end(self) -> None:
        with self._term.lock:
            if self._partial:
                self._emit(self._partial)
            lines = [line for area in self._areas.items() for line in plain_lines(area)]
            if lines:
                self._emit("\n".join(uimsg.sanitize(x) for x in lines))
            self._areas, self._partial = Areas(), ""
        self._on_change()

    def cancel(self) -> None:
        """Unblock a waiting question (it raises KeyboardInterrupt); the next one does not wait."""
        with self._term.lock:
            self._cancelled = True
        self._answered.set()

    # handlers --------------------------------------------------------------------------
    def output(self, p: dict) -> None:
        text = uimsg.sanitize(str(p.get("text", "")), newlines=True, tabs=True)
        with self._term.lock:
            head, newline, rest = (self._partial + text).rpartition("\n")
            if newline:
                self._emit(head)
            if len(rest) > PARTIAL_MAX:
                self._emit(rest)
                rest = ""
            if rest.strip():
                self.latest, self.stamp = rest, next(_stamps)
            self._partial = rest
        self._on_change()

    def log(self, p: dict) -> None:
        level = uimsg.sanitize(str(p.get("level", "info")))
        if level == "debug" and not self._verbose:
            return
        self.warn_text(f"{level}: {uimsg.sanitize(str(p.get('message', '')), newlines=True)}")

    def warn(self, message: str) -> None:
        self.warn_text(f"dock: {uimsg.sanitize(message, newlines=True)}")

    def warn_text(self, text: str) -> None:
        with self._term.lock:
            self._emit(text)
        self._on_change()

    def _apply(self, kind: str, data: dict) -> None:
        with self._term.lock:
            self._areas.apply(kind, data)
            self.stamp = next(_stamps)
        self._on_change()

    def bar(self, p: dict) -> None:
        self._apply("bar", uimsg.bar(p))

    def table(self, p: dict) -> None:
        self._apply("table", uimsg.table(p))

    def panel(self, p: dict) -> None:
        self._apply("panel", uimsg.panel(p))

    def clear(self, p: dict) -> None:
        data = uimsg.clear(p)
        with self._term.lock:
            self._areas.clear(data["kind"], data["id"])
        self._on_change()

    # questions -------------------------------------------------------------------------
    def prompt_user(self, p: dict) -> dict:
        return self._ask({"method": "prompt_user", "params": p})

    def form(self, p: dict) -> dict:
        uimsg.form(p)  # a malformed form is the plugin's error now, not a task that waits for ever
        return self._ask({"method": "form", "params": p})

    def pick(self, p: dict) -> dict:
        data = uimsg.pick(p)  # a malformed list is the plugin's error now, as for a form
        if all(r["blocked"] for r in data["rows"]):  # nothing to choose: the list is shown and nobody is asked
            with self._term.lock:
                self._emit("\n".join(picking.shown(data, None)))
            self._on_change()
            return {"keys": []}
        return self._ask({"method": "pick", "params": p})

    def _ask(self, question: dict) -> dict:
        with self._term.lock:
            if self._cancelled:
                raise KeyboardInterrupt
            self._answered.clear()
            self._reply, self.question = None, question
            self._task.state = "needs input"
        self._on_change()
        self._answered.wait()
        with self._term.lock:
            reply, self.question = self._reply, None
            if self._cancelled or reply is None:
                raise KeyboardInterrupt
            self._task.state = "running"
        self._on_change()
        if "error" in reply:  # the shell's thread could not get a usable answer
            raise uimsg.Invalid(reply["error"])
        return reply

    def answer(self, reply: dict) -> None:
        with self._term.lock:
            if self.question is None:
                return
            self._reply = reply
        self._answered.set()

    def handlers(self) -> dict:
        return {
            "output": self.output, "log": self.log, "bar": self.bar, "table": self.table, "panel": self.panel,
            "clear": self.clear, "prompt_user": self.prompt_user, "form": self.form, "pick": self.pick,
        }


class Tasks:
    def __init__(self, term, make_session: Callable[[Callable[[str], object]], object], on_change: Callable[[], None],
                 verbose: bool = False):
        self._term, self._make, self._on_change, self._verbose = term, make_session, on_change, verbose
        self._tasks: list[Task] = []
        self._ids = itertools.count(1)
        self._dirty = False
        self._worker = threading.local()  # `.ui`: the TaskUI of the task this thread runs

    def _changed(self) -> None:
        self._dirty = True
        self._on_change()

    def dirty(self) -> bool:
        """Something changed since the lines were last taken: the box should be drawn again."""
        return self._dirty

    # the registry ----------------------------------------------------------------------
    def start(self, line: str, manifest, command: str, args: Lines) -> Task:
        with self._term.lock:
            if self.running() >= MAX_TASKS:
                raise TooMany(f"at most {MAX_TASKS} background tasks")
            task = Task(next(self._ids), uimsg.sanitize(line))
            ui = task.ui = TaskUI(self._term, task, self._changed, self._verbose)
            finished = [t for t in self._tasks if not t.active()]
            for old in finished[:max(0, len(finished) - KEEP_FINISHED + 1)]:
                self._tasks.remove(old)
            self._tasks.append(task)
        session = None
        try:
            task.session = session = self._make(lambda plugin_id: ui)
            ui.cancel_session = session.cancel
            task.thread = threads.thread(lambda: self._run(task, manifest, command, args), name=f"dock-task-{task.id}")
        except BaseException:  # no slot stays taken by a task that never ran
            with self._term.lock:
                self._tasks.remove(task)
            if session is not None:
                try:
                    session.close()
                except Exception:
                    pass
            raise
        self._changed()
        return task

    def _run(self, task: Task, manifest, command: str, args: Lines) -> None:
        code = 1
        self._worker.ui = task.ui
        try:
            code = task.session.invoke(manifest, command, args)
        except BaseException as e:  # whatever it was, the task ends and says so
            task.ui.warn(f"{command}: {e}")
        finally:
            try:
                task.session.close()
            except BaseException as e:
                task.ui.warn(f"{command}: cannot stop its plugins: {e}")
            self._finish(task, code)

    def _finish(self, task: Task, code: int) -> None:
        with self._term.lock:
            task.ended = time.monotonic()
            task.state = ("done" if code == 0  # a run that finished first is done, whatever came after
                          else "cancelled" if task.cancel_requested else f"failed (exit {code})")
        task.ui.finish_line(task.state)
        self._changed()

    def list(self) -> Tasklist:
        with self._term.lock:
            return list(self._tasks)

    def find(self, task_id: int) -> Task | None:
        return next((t for t in self.list() if t.id == task_id), None)

    def running(self) -> int:
        with self._term.lock:
            return sum(t.active() for t in self._tasks)

    def cancel(self, task_id: int) -> bool:
        """Stop this task only. False when there is no such task, or it has ended."""
        with self._term.lock:  # the check and the mark are one step: _finish sees either both or neither
            task = next((t for t in self._tasks if t.id == task_id), None)
            if task is None or not task.active():
                return False
            task.cancel_requested = True
        task.ui.cancel()
        task.session.cancel()
        return True

    def cancel_all_and_wait(self, timeout: float) -> Tasklist:
        """Cancel every running task and wait up to `timeout` seconds for the workers (and their containers).
        Returns the tasks whose worker is still alive."""
        active = [t for t in self.list() if t.active()]
        for task in active:
            self.cancel(task.id)
        deadline = time.monotonic() + timeout
        for task in active:
            if task.thread is not None:
                task.thread.join(max(0.0, deadline - time.monotonic()))
        return [t for t in active if t.thread is not None and t.thread.is_alive()]

    def notice(self, text: str) -> bool:
        """What the core says (an image build) while this thread runs a task becomes a line of that task: True.
        On any other thread it does nothing and returns False: the caller says it where the box allows."""
        ui = getattr(self._worker, "ui", None)
        if ui is None:
            return False
        ui.warn_text(uimsg.sanitize(text, newlines=True))
        return True

    # questions -------------------------------------------------------------------------
    def question(self, task_id: int) -> dict | None:
        task = self.find(task_id)
        return task.ui.question if task is not None and task.state == "needs input" else None

    def answer(self, task_id: int, reply: dict) -> None:
        task = self.find(task_id)
        if task is not None:
            task.ui.answer(reply)

    # what the box shows ----------------------------------------------------------------
    def take_lines(self) -> Lines:
        """The finished lines of every task, once, to print above the box."""
        with self._term.lock:
            out = []
            for task in self._tasks:
                out += task.ui.take()
            self._dirty = False
            return out

    def area_lines(self, cols: int, max_rows: int) -> Lines:
        """The areas of the running tasks, each group under `[id] command`, at most `max_rows` lines of `cols` columns."""
        if max_rows <= 0:
            return []
        with self._term.lock:
            lines = []
            for task in self._tasks:
                body = task.ui.area_text() if task.active() else []
                if body:
                    lines += [f"[{task.id}] {task.line}", *(f"  {x}" for x in body)]
        lines = [cut(uimsg.sanitize(x), cols) for x in lines]
        if len(lines) > max_rows:
            lines = [*lines[:max_rows - 1], cut(f"… {len(lines) - max_rows + 1} more", cols)]
        return lines

    def status(self) -> str:
        """`N tasks · [id] latest line`, or `task N needs input`; "" when nothing runs."""
        with self._term.lock:
            active = [t for t in self._tasks if t.active()]
            if not active:
                return ""
            waiting = [t for t in active if t.state == "needs input"]
            if waiting:
                return f"task {waiting[0].id} needs input"
            label = f"{len(active)} task{'s' if len(active) != 1 else ''}"
            last = max(active, key=lambda t: t.ui.stamp)
            if not last.ui.latest:
                return label
            return f"{label} · [{last.id}] {cut(last.ui.latest, LATEST_COLS)}"
