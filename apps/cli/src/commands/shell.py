"""The interactive `dock>` shell: one long-lived Session, one operation per line."""

from __future__ import annotations

import contextlib
import os
import shlex
import signal
import sys
import threading

from hostkit import __version__, isolation, server
from hostkit.inputs import UsageError, parse_for
from hostkit.lifecycle import CANCEL_GRACE, Session
from hostkit.manifest import ManifestError
from hostkit.store import Store
from hostkit.uimsg import sanitize

from src.commands import flow, route
from src.terminal.editor import LineEditor
from src.terminal.stdio import ask_stdin
from src.terminal.term import Terminal
from src.ui.dock import Dock
from src.ui.live import ask_question
from src.ui.tasks import Tasks, TooMany
from src.ui.ui import live_mode, make_ui

PROMPT = "dock> "
BUILTINS = ["help", "version", "plugin", "search", "status", "doctor", "clean", "exit", "quit"]
SLASH = ["help", "exit", "quit", "clear", "status", "doctor", "clean", "version", "plugin", "search",  # the same handlers, after a "/"
         "bg", "tasks", "cancel", "fg", "do", "servers", "queue", "schedule"]                          # and the ones only a "/" has
NO_TASKS = "background tasks need the interactive terminal"
PLUGIN_SUBS = ["list", "info", "install", "build", "remove", "update"]


class Shell:
    def __init__(self, store: Store, session: Session, input_fn=input, readline=None, verbose: bool = False,
                 interactive: bool | None = None, ask=None):
        self.store = store
        self.session = session
        self.input_fn = input_fn
        self.readline = readline  # the readline module, or None when unavailable
        self.verbose = verbose
        self.interactive = interactive  # None: stdin is a terminal; a piped shell never asks
        self.ask = ask
        self.dock = None  # the Dock when the inline TUI is on screen
        self.tasks: Tasks | None = None  # background tasks: only with the dock
        self.answer_with = None  # (question of a task) -> reply: asks it on the terminal
        self._reap_error: str | None = None  # last config error shown, so it is shown once
        # (id, pid, lstart) of the servers this shell (or a /bg task of it) started: stopped when it ends, and only
        # while the record is still that very process
        self.started_servers: set[tuple[str, int, str]] = set()
        self.status_seams: dict = {}  # test seams of `status` (facts, runner, probe, ...)
        self.doctor_seams: dict = {}  # test seams of `doctor` (run, http_get, ...)
        self.clean_seams: dict = {}  # test seams of `clean` (hub, run, live_servers, ...)
        self._leaving = False  # a SIGTERM/SIGHUP is already ending the shell
        self.adopt(session)

    def adopt(self, session: Session) -> Session:
        """Have this session note the servers it starts in the shell's set (every /bg task has a Session of its own)."""
        session.started_servers = self.started_servers
        return session

    def _reap(self) -> None:
        try:
            self._reap_idle()
        except KeyboardInterrupt:  # Ctrl-C while stopping a plugin: back to the prompt
            print()

    def _reap_idle(self) -> None:
        try:
            timeout = self.store.idle_timeout()
        except ManifestError as e:  # config.toml is broken: keep the shell, skip reaping
            if str(e) != self._reap_error:
                self._reap_error = str(e)
                print(f"dock: {e}; idle plugins are not stopped until it is fixed", file=sys.stderr)
            return
        self._reap_error = None
        for plugin_id in self.session.reap_idle(timeout):
            if self.verbose:
                print(f"dock: stopped idle {plugin_id}", file=sys.stderr)

    def _save_history(self) -> None:
        if self.readline is None:
            return
        old = os.umask(0o077)  # it records what the user typed: private from the moment it is created
        try:
            self.readline.write_history_file(self.store.history_path)
            os.chmod(self.store.history_path, 0o600)  # and one an older dock made is made private too
        except OSError as e:
            print(f"dock: cannot write history: {e}", file=sys.stderr)
        finally:
            os.umask(old)

    def _remember(self, line: str) -> None:
        if self.readline is not None:
            self.readline.add_history(_escape(line))

    def candidates(self, line: str, text: str) -> list[str]:
        if line.startswith("/") and " " not in line.lstrip():  # a slash command's name
            return [f"/{n}" for n in SLASH if f"/{n}".startswith(text)]
        words = line.lstrip().removeprefix("/").split()
        done = words if line.endswith(" ") else words[:-1]  # words before the one being typed
        if not done or done == ["bg"]:
            names = set(BUILTINS) if not done else set()
            for entry in self.store.index().values():
                names.update(sanitize(n) for n in entry["commands"])  # an old index may hold what load refuses now
            return sorted(n for n in names if n.startswith(text))
        if done[0] in ("cancel", "fg") and len(done) == 1 and self.tasks is not None:
            return [str(t.id) for t in self.tasks.list() if t.active() and str(t.id).startswith(text)]
        if done == ["servers"]:
            return [s for s in ("stop",) if s.startswith(text)]
        if done == ["servers", "stop"]:
            return sorted(e["id"] for e in server.running(self.store) if e["id"].startswith(text))
        if done == ["plugin"]:
            return [s for s in PLUGIN_SUBS if s.startswith(text)]
        if len(done) == 2 and done[0] == "plugin" and done[1] in ("info", "build", "remove"):
            return sorted(i for i in self.store.index() if i.startswith(text))
        if done[:2] == ["plugin", "update"]:
            return sorted(i for i in self.store.index() if i.startswith(text) and i not in done)
        return []

    def complete(self, text: str, state: int) -> str | None:
        matches = self.candidates(self.readline.get_line_buffer(), text)
        return matches[state] if state < len(matches) else None

    def loop(self) -> int:
        with self._exit_signals():
            return self._loop()

    @contextlib.contextmanager
    def _exit_signals(self):
        """SIGTERM and SIGHUP end the shell through its normal way out (SystemExit), so what it started is stopped."""
        if threading.current_thread() is not threading.main_thread():
            yield
            return
        old = {sig: signal.signal(sig, self._on_signal) for sig in (signal.SIGTERM, signal.SIGHUP)}
        try:
            yield
        finally:
            for sig, handler in old.items():
                signal.signal(sig, handler)

    def _on_signal(self, signum, frame) -> None:
        if not self._leaving:  # a second signal does not cut the stopping short
            self._leaving = True
            raise SystemExit(128 + signum)

    def _loop(self) -> int:
        try:
            while True:
                self._reap()
                try:
                    line = self.input_fn(PROMPT)
                except EOFError:
                    print()
                    if self._confirm_exit():
                        break
                    continue
                except KeyboardInterrupt:
                    if self.dock is None or not self.dock.fits():  # the box's editor already ended the line
                        print()
                    continue
                self._reap()  # the wait at the prompt counts as idle time too
                try:
                    if not self.run_line(line):
                        break
                except KeyboardInterrupt:
                    print()
        finally:
            self._leaving = True  # first: a signal from here on is a no-op, so the cleanup below always finishes
            self._save_history()
            try:
                try:
                    if self.tasks is not None:  # no task, thread or container outlives the shell
                        self._stop_tasks()
                except KeyboardInterrupt:  # a second Ctrl-C: stop waiting
                    pass
                finally:
                    self.session.close()
            finally:
                self._stop_servers()  # after the plugins that use them
        return 0

    def _stop_servers(self) -> None:
        """Stop every server this shell started (not one an earlier run started, nor one started by hand)."""
        owned = {i: (pid, lstart) for i, pid, lstart in self.started_servers}
        ids = sorted(owned)
        if not ids:
            return
        with contextlib.suppress(OSError):  # the message is best-effort: a hung-up terminal fails every write (EIO)
            print(f"stopping {len(ids)} server{'s' if len(ids) != 1 else ''}…", flush=True)
        try:
            server.stop_many(self.store, ids, expected=owned)
        except KeyboardInterrupt:  # a second Ctrl-C: they are stopped within seconds anyway
            server.stop_many(self.store, ids, grace=1.0, expected=owned)
        finally:
            self.started_servers.clear()

    def _stop_tasks(self) -> None:
        n = self.tasks.running()
        if n:
            with contextlib.suppress(OSError):  # best-effort, as in _stop_servers
                print(f"stopping {n} task{'s' if n != 1 else ''}…", flush=True)
        for task in self.tasks.cancel_all_and_wait(CANCEL_GRACE + 1):
            print(f"dock: task {task.id} did not stop", file=sys.stderr)

    def _confirm_exit(self) -> bool:
        """Leaving with background tasks running asks first (they are cancelled when the shell ends)."""
        n = self.tasks.running() if self.tasks is not None else 0
        if n == 0:
            return True
        try:
            answer = (self.ask or ask_stdin)(f"{n} task{'s' if n != 1 else ''} running, exit anyway? [y/N] ")
        except KeyboardInterrupt:  # Ctrl-C at the question is a "no"
            print()
            return False
        return (answer or "").strip().lower() in ("y", "yes")

    def run_line(self, line: str) -> bool:
        """Run one input line. False means the shell should exit."""
        from src import main  # lazy: main imports this module

        if not line.strip():
            return True
        self._remember(line)
        try:
            words = shlex.split(line)
        except ValueError as e:
            print(f"dock: {e}", file=sys.stderr)
            return True
        name, args = words[0], words[1:]
        slash = name.startswith("/")
        if slash:
            name = name[1:]
            if name not in SLASH:
                print(f"unknown command: /{sanitize(name)} (try /help)", file=sys.stderr)
                return True
        try:
            if name in ("exit", "quit"):
                return not self._confirm_exit()
            if slash and name == "clear":
                if self.dock is not None:
                    self.dock.clear_screen()
                elif sys.stdout.isatty():
                    print("\x1b[H\x1b[2J", end="", flush=True)
            elif name == "help":
                main.cmd_help(self.store, in_shell=True)
            elif name == "version":
                print(f"dock {__version__}")
            elif name == "search":
                main.cmd_search(self.store, args)
            elif name == "status":
                from src.commands import status

                status.cmd_status(self.store, args, head=self._status, **self.status_seams)
            elif name == "doctor":
                from src.commands import doctor

                doctor.cmd_doctor(self.store, args, **self.doctor_seams)
            elif name == "clean":
                from src.commands import clean

                clean.cmd_clean(self.store, args, interactive=False, shell=True, **self.clean_seams)  # never asks
            elif slash and name in ("bg", "tasks", "cancel", "fg"):
                self._tasks_command(name, args)
            elif name == "plugin":
                self._plugin(main, args)
            elif slash and name == "servers":
                self._servers(main, args)
            elif slash and name == "queue":
                self._queue(args)
            elif slash and name == "schedule":
                self._schedule(args)
            elif slash and name == "do":
                self._do(main, line.lstrip()[3:].strip())
            elif self.dock is not None and self._unknown(name):
                self._routed(main, line, words)
            else:
                manifest, command = self.store.resolve(name, help_hint="/help")
                self._run(manifest, command, args, name)
        except ManifestError as e:
            print(f"dock: {e}", file=sys.stderr)
        except UsageError as e:
            print(f"dock: {name.split(':', 1)[-1]}: {e}", file=sys.stderr)
        return True

    def _run(self, manifest, command, args: list[str], name: str) -> None:
        code = self._invoke(manifest, command, args, name)
        if code not in (0, 130):
            print(f"exit {code}", file=sys.stderr)

    def _unknown(self, name: str) -> bool:
        """No installed command is called `name` (and it is not a `plugin:command` pick)."""
        return ":" not in name and not any(name in e["commands"] for e in self.store.index().values())

    def _hide(self) -> None:
        if self.dock is not None:  # the terminal is cooked once the box is erased: questions and output are plain
            self.dock.hide()

    def _routed(self, main, line: str, words: list[str]) -> None:
        """An unknown request: one installed keyword match runs, else the planner (a catalog plugin only gets a hint)."""
        try:
            r = route.route(self.store, words)
        except ManifestError as e:  # a broken catalog config or installed manifest
            print(f"dock: {e}", file=sys.stderr)
            return
        if isinstance(r, route.Run):
            self._hide()
            print(route.describe(r))
            self._run(r.manifest, r.command, r.args, r.command)
        elif route.planner_ready(self.store):
            self._do(main, line)
        else:
            print(sanitize(f"dock: {r.hint or f'unknown command {words[0]!r}. Run /help.'}"), file=sys.stderr)
            for text in route.candidate_lines(r.candidates):
                print(text, file=sys.stderr)

    def _queue(self, args: list[str]) -> None:
        """`/queue …`: the same as `dock queue …`; `/queue run` runs in the foreground (Ctrl-C stops it)."""
        from src.commands import queue

        self._hide()
        try:  # its messages say what went wrong: no "exit N" line
            queue.cmd_queue(self.store, args, verbose=self.verbose, interactive=self.interactive, ask=self.ask)
        except KeyboardInterrupt:  # Ctrl-C: back to the prompt
            print()

    def _schedule(self, args: list[str]) -> None:
        """`/schedule …`: the same as `dock schedule …`, but for the agent's own `check`, which would load the saved
        settings into this shell and run jobs in it: it only gets the usage text."""
        from src.commands import schedule

        self._hide()
        if args[:1] == ["check"]:
            args = []
        try:
            schedule.cmd_schedule(self.store, args, interactive=self.interactive, ask=self.ask)
        except KeyboardInterrupt:  # Ctrl-C: back to the prompt
            print()

    def _do(self, main, request: str) -> None:
        if not request:
            print("usage: /do <request>", file=sys.stderr)
            return
        self._hide()
        if self.dock is not None:
            self.dock.state = "running do"
        try:
            flow.cmd_do(self.store, ["--", request], interactive=self.interactive, ask=self.ask, verbose=self.verbose)
        except KeyboardInterrupt:  # Ctrl-C: back to the prompt
            print()
        finally:
            if self.dock is not None:
                self.dock.state = "idle"

    def _invoke(self, manifest, command, args: list[str], name: str) -> int:
        """Run a plugin command. With the dock on screen, the live areas own the bottom while it runs."""
        if self.dock is None:
            return self.session.invoke(manifest, command, args)
        self.dock.state = f"running {name}"
        self.dock.hide()
        try:  # what the tasks say waits in their models: the prompt prints it
            return self.session.invoke(manifest, command, args)
        finally:
            self.dock.state = "idle"

    # background tasks --------------------------------------------------------------------
    def _tasks_command(self, name: str, args: list[str]) -> None:
        if self.tasks is None:
            print(NO_TASKS, file=sys.stderr)
        elif name == "bg":
            self._bg(args)
        elif name == "tasks":
            self._list_tasks()
        else:
            self._task_by_id(name, args)

    def _bg(self, args: list[str]) -> None:
        if not args:
            print("usage: /bg <command> [args...]", file=sys.stderr)
            return
        manifest, command = self.store.resolve(args[0], help_hint="/help")
        try:
            parse_for(manifest, command, args[1:])  # here, so a usage error shows now and not in a task that dies
            task = self.tasks.start(sanitize(" ".join(args)), manifest, command, args[1:])
        except UsageError as e:
            print(f"dock: {sanitize(args[0])}: {e}", file=sys.stderr)
        except TooMany as e:
            print(f"dock: {e}", file=sys.stderr)
        else:
            print(f"[{task.id}] started: {task.line}")

    def _list_tasks(self) -> None:
        tasks = self.tasks.list()
        if not tasks:
            print("no background tasks")
        for t in tasks:
            m, sec = divmod(int(t.elapsed()), 60)
            print(f"{t.id:<3} {t.state:<16} {f'{m}m{sec:02d}s' if m else f'{sec}s':<7} {t.line}")

    def _task_by_id(self, name: str, args: list[str]) -> None:
        if len(args) != 1 or not (args[0].isascii() and args[0].isdigit()):
            print(f"usage: /{name} <id>", file=sys.stderr)
            return
        task_id = int(args[0])
        task = self.tasks.find(task_id)
        if task is None:
            print(f"no task {task_id}", file=sys.stderr)
        elif name == "cancel":
            if not self.tasks.cancel(task_id):
                print(f"task {task_id} is not running", file=sys.stderr)
        else:
            question = self.tasks.question(task_id)
            if question is None or self.answer_with is None:
                print(f"task {task_id} is not waiting for input", file=sys.stderr)
                return
            print(f"[{task_id}] {task.line}", file=sys.stderr)
            self.tasks.answer(task_id, self.answer_with(question))  # Ctrl-C leaves it waiting

    def _status(self) -> None:
        procs = self.session.running()
        running = [t for t in self.tasks.list() if t.active()] if self.tasks is not None else []
        if not procs and not running:
            print("no plugins running")
        for plugin_id, idle, runtime in procs:
            m, sec = divmod(int(idle), 60)
            print(f"{plugin_id:<20} running   idle {m}m{sec:02d}s   {isolation.runtime_label(runtime)}")
        for t in running:  # a task owns its own plugins: it is listed as the one thing running for it
            print(f"[{t.id}] {t.state:<16} background task: {t.line}")

    def _servers(self, main, args: list[str]) -> None:
        if args in ([], ["list"]):
            main.cmd_server(self.store, ["list"])
        elif len(args) == 2 and args[0] == "stop":
            if main.cmd_server(self.store, args) == 0:
                self.started_servers.difference_update({t for t in self.started_servers if t[0] == args[1]})
        else:
            print("usage: /servers [stop <id>]", file=sys.stderr)

    def _plugin(self, main, args: list[str]) -> None:
        if len(args) == 2 and args[0] == "remove":
            self.session.stop_plugin(args[1])
            main.cmd_plugin(self.store, args)
        elif args[:1] == ["install"]:  # a running copy is stopped only after the install is approved
            main.cmd_plugin_install(self.store, args[1:], stop=self.session.stop_plugin,
                                    interactive=self.interactive, ask=self.ask)
        elif args[:1] == ["update"]:
            main.cmd_plugin_update(self.store, args[1:], stop=self.session.stop_plugin,
                                   interactive=self.interactive, ask=self.ask)
        else:
            main.cmd_plugin(self.store, args)


_MULTILINE = "#dock-ml:"  # starts a history row that holds a multi-line entry (see _escape)


def _escape(line: str) -> str:
    """A history entry as one row of the file. Only a multi-line entry has no other way through libedit/readline:
    it is written as `_MULTILINE` and the text with `\\` and newlines escaped. Any other entry is stored as typed
    (a one-line entry that itself starts with the marker is escaped too, so it reads back as it was)."""
    if "\n" not in line and not line.startswith(_MULTILINE):
        return line
    return _MULTILINE + line.replace("\\", "\\\\").replace("\n", "\\n")


def _unescape(row: str) -> str:
    """Undo `_escape`; a row without the marker is an entry as typed, whatever backslashes it has."""
    if not row.startswith(_MULTILINE):
        return row
    out, rest, i = [], row[len(_MULTILINE):], 0
    while i < len(rest):
        pair = rest[i:i + 2]
        if pair in ("\\\\", "\\n"):
            out.append("\\" if pair == "\\\\" else "\n")
            i += 2
        else:
            out.append(rest[i])
            i += 1
    return "".join(out)


def _setup_readline(store: Store):
    """Import and configure readline; None when disabled or unavailable (R16)."""
    if os.environ.get("DOCK_NO_READLINE"):
        return None
    try:
        import readline
    except ImportError:
        return None
    readline.set_auto_history(False)
    readline.set_history_length(1000)
    if store.history_path.exists():
        try:
            readline.read_history_file(store.history_path)
        except OSError:
            pass
    readline.set_completer_delims(" ")
    readline.parse_and_bind("bind ^I rl_complete" if "libedit" in (readline.__doc__ or "") else "tab: complete")
    return readline


def _history(readline) -> list[str]:
    """The saved history, oldest first, for the inline editor."""
    if readline is None:
        return []
    return [_unescape(readline.get_history_item(i)) for i in range(1, readline.get_current_history_length() + 1)]


def start(store: Store, verbose: bool) -> int:
    isolation.sweep(store)
    readline = _setup_readline(store)
    if live_mode() and sys.stdin.isatty():  # the inline shell: our own editor, live areas above the prompt
        term = Terminal()
        term.install()
        try:
            dock = Dock(term)  # the editor draws the box only while the terminal is big enough for it

            foreground = []  # the live area of the run that owns the terminal

            def make(pid):
                ui = make_ui(pid, verbose, term)
                ui.footer = dock.footer  # the status bar stays at the bottom while a plugin runs
                foreground[:] = [ui]
                return ui

            def wake():  # a task changed: the status bar of a foreground run shows it now
                for ui in foreground:
                    getattr(ui, "wake", lambda: None)()

            shell = Shell(store, Session(store, make, verbose=verbose), readline=readline, verbose=verbose)
            editor = LineEditor(term, _history(readline), shell.candidates)
            shell.dock = editor.dock = dock
            shell.tasks = dock.tasks = Tasks(term, lambda ui_factory: shell.adopt(Session(store, ui_factory, verbose=verbose)),
                                             wake, verbose)  # one Session each: a Session runs one invoke at a time

            def notice(text):  # an image build says so: never on stderr behind the box
                if not shell.tasks.notice(text):
                    dock.print_above(text)

            store.notice = notice
            shell.answer_with = lambda question: ask_question(term, question)
            shell.input_fn = editor.readline
            return shell.loop()
        finally:
            term.close()
    shell = Shell(store, Session(store, lambda pid: make_ui(pid, verbose), verbose=verbose), readline=readline, verbose=verbose)
    if readline is not None:
        readline.set_completer(shell.complete)
    return shell.loop()
