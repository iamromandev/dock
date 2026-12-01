"""The interactive `dock>` shell: one long-lived Session, one operation per line."""

from __future__ import annotations

import os
import shlex
import sys

from hostkit import __version__, isolation
from hostkit.inputs import UsageError
from hostkit.lifecycle import Session
from hostkit.manifest import ManifestError
from hostkit.store import Store
from hostkit.uimsg import sanitize

from src.terminal.editor import LineEditor
from src.terminal.term import Terminal
from src.ui.dock import Dock
from src.ui.ui import live_mode, make_ui

PROMPT = "dock> "
BUILTINS = ["help", "version", "plugin", "search", "status", "exit", "quit"]
SLASH = ["help", "exit", "quit", "clear", "status", "version", "plugin", "search"]  # the same handlers, after a "/"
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
        self._reap_error: str | None = None  # last config error shown, so it is shown once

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
        if not done:
            names = set(BUILTINS)
            for entry in self.store.index().values():
                names.update(sanitize(n) for n in entry["commands"])  # an old index may hold what load refuses now
            return sorted(n for n in names if n.startswith(text))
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
        try:
            while True:
                self._reap()
                try:
                    line = self.input_fn(PROMPT)
                except EOFError:
                    print()
                    break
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
            self._save_history()
            self.session.close()
        return 0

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
                return False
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
                self._status()
            elif name == "plugin":
                self._plugin(main, args)
            else:
                manifest, command = self.store.resolve(name, help_hint="/help")
                code = self._invoke(manifest, command, args, name)
                if code not in (0, 130):
                    print(f"exit {code}", file=sys.stderr)
        except ManifestError as e:
            print(f"dock: {e}", file=sys.stderr)
        except UsageError as e:
            print(f"dock: {name.split(':', 1)[-1]}: {e}", file=sys.stderr)
        return True

    def _invoke(self, manifest, command, args: list[str], name: str) -> int:
        """Run a plugin command. With the dock on screen, the live areas own the bottom while it runs."""
        if self.dock is None:
            return self.session.invoke(manifest, command, args)
        self.dock.state = f"running {name}"
        self.dock.hide()
        try:
            return self.session.invoke(manifest, command, args)
        finally:
            self.dock.state = "idle"

    def _status(self) -> None:
        procs = self.session.running()
        if not procs:
            print("no plugins running")
        for plugin_id, idle, runtime in procs:
            m, sec = divmod(int(idle), 60)
            print(f"{plugin_id:<20} running   idle {m}m{sec:02d}s   {isolation.runtime_label(runtime)}")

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

            def make(pid):
                ui = make_ui(pid, verbose, term)
                ui.footer = dock.footer  # the status bar stays at the bottom while a plugin runs
                return ui

            shell = Shell(store, Session(store, make, verbose=verbose), readline=readline, verbose=verbose)
            editor = LineEditor(term, _history(readline), shell.candidates)
            shell.dock = editor.dock = dock
            shell.input_fn = editor.readline
            return shell.loop()
        finally:
            term.close()
    shell = Shell(store, Session(store, lambda pid: make_ui(pid, verbose), verbose=verbose), readline=readline, verbose=verbose)
    if readline is not None:
        readline.set_completer(shell.complete)
    return shell.loop()
