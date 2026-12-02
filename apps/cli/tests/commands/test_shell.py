"""End-to-end tests for the interactive shell. Run `make test`."""

import contextlib
import errno
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
PROBE = ROOT / "tests" / "fixtures" / "probe"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

sys.path.insert(0, str(ROOT / "tests" / "tui"))

import dockenv
from fakesession import FakeSession, hold_until_cancelled, wait_until as wait_until_fast
from faketerm import FakeTerm
from hostkit import server
from hostkit.inputs import UsageError
from hostkit.manifest import ManifestError
from hostkit.store import Store

PROMPT = "dock> "
SERVE = ROOT.parents[1] / "packages" / "py" / "hostkit" / "tests" / "fixtures" / "server" / "serve.py"  # a stand-in


def free_port():
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def server_plugin(parent, pid, port):
    """A plugin folder (command `go`) whose [server] runs the stand-in on `port`."""
    root = Path(parent) / pid
    (root / "bin").mkdir(parents=True)
    (root / "bin" / "py").write_text(f'#!/bin/sh\nexec {sys.executable} "$@"\n')
    (root / "bin" / "py").chmod(0o755)
    (root / "Dockerfile").write_text("FROM scratch\n")
    (root / "plugin.toml").write_text(
        f'id = "{pid}"\nversion = "0.1.0"\napi_version = "2"\n\n[run]\ncontainer = {{ cmd = "x" }}\n\n'
        f'[[commands]]\nname = "go"\n\n[server]\ncmd = "bin/py"\nargs = ["{SERVE}", "{port}", "ok"]\n'
        f"port = {port}\nstart_timeout = 30\n"
    )
    return root


def wait_until(predicate, timeout=15.0, interval=0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


class ShellProc:
    """A running `dock shell` (or other dock command) whose output can be waited on."""

    def __init__(self, env, *args):
        self.p = subprocess.Popen(
            [sys.executable, "-m", "src", *(args or ("shell",))],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            cwd=ROOT,
            **dockenv.SIGINT_DEFAULT,
        )
        self.out = ""
        self.err = ""
        self._threads = [
            threading.Thread(target=self._pump, args=(self.p.stdout, "out"), daemon=True),
            threading.Thread(target=self._pump, args=(self.p.stderr, "err"), daemon=True),
        ]
        for t in self._threads:
            t.start()

    def _pump(self, stream, name):
        for ch in iter(lambda: stream.read(1), ""):
            setattr(self, name, getattr(self, name) + ch)

    def send(self, line):
        self.p.stdin.write(line + "\n")
        self.p.stdin.flush()

    def wait_for(self, text, count=1, stream="out", timeout=15.0):
        ok = wait_until(lambda: getattr(self, stream).count(text) >= count, timeout)
        if not ok:
            self.p.kill()
        assert ok, (
            f"timed out waiting for {text!r} x{count} on {stream}\nstdout: {self.out!r}\nstderr: {self.err!r}"
        )

    def sigint(self):
        self.p.send_signal(signal.SIGINT)

    def finish(self, timeout=30.0):
        try:
            self.p.stdin.close()
        except OSError:
            pass
        try:
            self.p.wait(timeout=timeout)
        finally:
            self.p.kill()
        self._close()
        return self.p.returncode

    def _close(self):
        for t in self._threads:
            t.join(5)
        for stream in (self.p.stdin, self.p.stdout, self.p.stderr):
            stream.close()

    def kill(self):
        self.p.kill()
        self.p.wait()
        self._close()


class ShellE2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.plugins = (ROOT / "tests" / "fixtures" / "probe", ROOT / "tests" / "fixtures" / "uiprobe")
        dockenv.prebuild_plugins(*cls.plugins)
        cls.home = tempfile.mkdtemp(prefix="dock-shell-home-")
        cls.env = {**os.environ, "DOCK_HOME": cls.home, "PYTHONPATH": str(ROOT)}
        for path in cls.plugins:
            r = cls.dock("plugin", "install", str(path))
            assert r.returncode == 0, r.stderr
        dockenv.write_config(
            cls.home, dockenv.require_runtime()
        )  # a first install asks the runtime nothing, so setting the runtime here is only the last step of the setup

    @staticmethod
    def cid(home):
        """The container id the probe wrote when it last ran its `pid` or `stubborn` command."""
        return Path(home, "data", "dev.dock.probe", "cid").read_text()

    @classmethod
    def dock(cls, *args, stdin="", env=None):
        return subprocess.run(
            [sys.executable, "-m", "src", *args],
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
            env=env or cls.env,
            cwd=ROOT,
            timeout=120,
            **dockenv.SIGINT_DEFAULT,
        )

    def shell(self, stdin, env=None):
        return self.dock("shell", stdin=stdin, env=env)

    def starts(self, plugin_id):
        log = Path(self.home, "logs", f"{plugin_id}.log")
        return log.read_text().count(" start ") if log.exists() else 0

    def setUp(self):
        for f in Path(self.home, "logs").glob("*.log"):
            f.unlink()

    def shell_proc(self, env=None, *args):
        sp = ShellProc(env or self.env, *args)
        self.addCleanup(sp.kill)
        return sp

    def private_home(self, *plugins, config=None):
        """A fresh DOCK_HOME with the named fixture plugins installed; returns (home, env)."""
        home = tempfile.mkdtemp(prefix="dock-shell-priv-")
        env = {**self.env, "DOCK_HOME": home}
        for name in plugins:
            r = self.dock("plugin", "install", str(ROOT / "tests" / "fixtures" / name), env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
        dockenv.write_config(
            home, dockenv.require_runtime()
        )  # a first install asks the runtime nothing, so setting the runtime here is only the last step of the setup
        if config:
            dockenv.add_config(home, config)
        return home, env

    # AC1

    # AC2

    # AC4

    # AC5

    # AC6

    # R7: a cancel that reaches a plugin with nothing in flight changes nothing

    # AC8

    # AC11
    def _idle_run(self, timeout):
        home = tempfile.mkdtemp(prefix="dock-shell-idle-")
        env = {**self.env, "DOCK_HOME": home}
        self.dock("plugin", "install", str(PROBE), env=env)
        dockenv.write_config(
            home, dockenv.require_runtime()
        )  # a first install asks the runtime nothing, so setting the runtime here is only the last step of the setup
        dockenv.add_config(home, f"[shell]\nidle_timeout = {timeout}\n")
        p = subprocess.Popen(
            [sys.executable, "-m", "src", "shell"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            cwd=ROOT,
            **dockenv.SIGINT_DEFAULT,
        )
        p.stdin.write("echoargs Bob\n")
        p.stdin.flush()
        seen = ""
        while (
            '"args": ["Bob"]' not in seen
        ):  # the container start is not instant: idle time counts from the reply
            line = p.stdout.readline()
            if line == "":
                p.kill()
                self.fail(f"the shell ended before echoing: {p.stderr.read()}")
            seen += line
        time.sleep(2.5)
        out, _ = p.communicate("\nstatus\n", timeout=60)
        return out

    # AC12

    # AC13
    def _shell_obj(self):
        sys.path.insert(0, str(ROOT))
        from src.commands.shell import Shell
        from hostkit.store import Store

        return Shell(Store(Path(self.home)), mock.Mock())

    def test_completion(self):
        import types

        sh = self._shell_obj()
        with self.subTest("first word"):
            self.assertEqual(sh.candidates("ec", "ec"), ["echoargs"])
        with self.subTest("plugin subcommands and ids"):
            self.assertEqual(
                sh.candidates("plugin ", ""), ["list", "info", "install", "build", "remove", "update"]
            )
            self.assertEqual(sh.candidates("plugin update ", ""), ["dev.dock.probe", "dev.dock.uiprobe"])
            self.assertEqual(sh.candidates("plugin update dev.dock.probe ", ""), ["dev.dock.uiprobe"])
            self.assertEqual(
                sh.candidates("plugin info dev.dock.", "dev.dock."), ["dev.dock.probe", "dev.dock.uiprobe"]
            )
            self.assertEqual(sh.candidates("plugin build dev.dock.u", "dev.dock.u"), ["dev.dock.uiprobe"])
        with self.subTest("complete uses line buffer and state"):
            sh.readline = types.SimpleNamespace(get_line_buffer=lambda: "he")
            self.assertEqual(sh.complete("he", 0), "help")
            self.assertIsNone(sh.complete("he", 1))

    # AC14
    @staticmethod
    def history(home):
        # libedit writes a header line and escapes spaces as \\040
        lines = Path(home, "history").read_text().splitlines()
        return [l.replace("\\040", " ") for l in lines if l != "_HiStOrY_V2_"]

    # ---- startup failures and interrupts ---------------------------------------
    # ---- cancel that is ignored -------------------------------------------------
    def _assert_stubborn_plugin_replaced(self, sh):
        cid = self.cid(self.home)
        sh.send("code 2")  # would hang behind the stuck plugin if it were kept
        sh.wait_for("exit 2", stream="err", timeout=20)
        self.assertEqual(sh.finish(), 0, sh.err)
        self.assertNotIn("stubborn late", sh.out)
        self.assertEqual(self.starts("dev.dock.probe"), 2)
        self.assertTrue(dockenv.wait_container_gone(cid), "the stuck plugin container is still running")

    # ---- exit paths, built-ins ----------------------------------

    # ---- idle reaping ---------------------------------------------------------------


class ShellUnit(unittest.TestCase):
    """Shell loop behaviour driven by a fake session and scripted input."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="dock-shell-unit-"))
        self.store = Store(self.home)

    def run_loop(self, reap_results, lines):
        from src.commands.shell import Shell

        session = mock.Mock()
        session.reap_idle.side_effect = list(reap_results) + [[]] * 10
        feed = iter(lines)

        def input_fn(_prompt):
            try:
                return next(feed)
            except StopIteration:
                raise EOFError from None

        shell = Shell(self.store, session, input_fn=input_fn)
        with mock.patch("builtins.print"):
            code = shell.loop()
        return code, session

    def test_ctrl_c_while_reaping_keeps_the_shell_running(self):
        with self.subTest("before the prompt"):
            code, session = self.run_loop([KeyboardInterrupt()], ["version"])
            self.assertEqual(code, 0)
            session.close.assert_called_once()
        with self.subTest("after a line"):
            # the first reap (before the prompt) succeeds, the second (after the line) is interrupted
            code, session = self.run_loop([[], KeyboardInterrupt()], ["version", "version"])
            self.assertEqual(code, 0)
            session.close.assert_called_once()
            self.assertGreaterEqual(session.reap_idle.call_count, 4)



class SlashCommands(unittest.TestCase):
    def setUp(self):
        from src.commands.shell import Shell

        self.store = Store(Path(tempfile.mkdtemp(prefix="dock-slash-")))
        session = mock.Mock()
        session.running.return_value = []
        self.shell = Shell(self.store, session)

    def run_line(self, line):
        import contextlib
        import io

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            result = self.shell.run_line(line)
        return result, out.getvalue(), err.getvalue()

    def _slash_commands_behave_like_the_bare_builtins(self):
        for name in ("help", "version", "status"):
            with self.subTest(name):
                self.assertEqual(self.run_line("/" + name), self.run_line(name))
        self.assertIn("/clear", self.run_line("/help")[1])
        self.assertEqual(self.run_line("/search"), self.run_line("search"))
        self.assertEqual(self.run_line("/plugin list"), self.run_line("plugin list"))

    def test_slash_commands_unknown_commands_exit_quit_and_clear(self):
        for check in (self._slash_commands_behave_like_the_bare_builtins, self._clear_redraws_through_the_dock,
                      self._clear_without_a_dock_writes_no_escape_codes_unless_stdout_is_a_tty,
                      self._unknown_word_points_to_slash_help, self._slash_exit_and_quit_end_the_shell, self._unknown_slash_command_is_reported_and_the_shell_continues, self._unknown_slash_command_name_is_sanitised,
                      self._ctrl_c_in_the_box_adds_no_blank_line_after_the_echoed_one,
                      self._tab_completes_slash_commands_and_plugin_names, self._keyword_routing_runs_installed_command,
                      self._keyword_routing_installs_after_the_question, self._keyword_routing_updates_only_after_the_question,
                      self._keyword_routing_ignores_exact_names_builtins_and_no_dock,
                      self._unmatched_request_goes_to_the_planner_or_lists_candidates, self._slash_do_hands_the_request_to_the_planner,
                      self._every_way_out_stops_the_servers_this_shell_started_and_only_those,
                      self._servers_lists_and_stops_what_dock_started):
            with self.subTest(check.__name__.strip("_")):
                self.setUp()
                check()

    def _unknown_word_points_to_slash_help(self):
        result, out, err = self.run_line("play music")
        self.assertTrue(result)
        self.assertEqual((out, err), ("", "dock: unknown command 'play'. Run /help.\n"))

    def _slash_exit_and_quit_end_the_shell(self):
        self.assertFalse(self.run_line("/exit")[0])
        self.assertFalse(self.run_line("/quit")[0])

    def _unknown_slash_command_is_reported_and_the_shell_continues(self):
        result, out, err = self.run_line("/nope arg")
        self.assertTrue(result)
        self.assertEqual((out, err), ("", "unknown command: /nope (try /help)\n"))

    def _unknown_slash_command_name_is_sanitised(self):
        _, _, err = self.run_line("/a\x1b[2Jb")
        self.assertNotIn("\x1b", err)

    def _clear_without_a_dock_writes_no_escape_codes_unless_stdout_is_a_tty(self):
        import contextlib
        import io

        class Tty(io.StringIO):
            def isatty(self):
                return True

        for tty, expected in ((io.StringIO(), ""), (Tty(), "\x1b[H\x1b[2J")):
            with self.subTest(type(tty).__name__), contextlib.redirect_stdout(tty):
                self.shell.run_line("/clear")
            self.assertEqual(tty.getvalue(), expected)

    def _ctrl_c_in_the_box_adds_no_blank_line_after_the_echoed_one(self):
        from src.commands.shell import Shell

        dock = mock.Mock()
        dock.fits.return_value = True
        feed = iter([KeyboardInterrupt(), EOFError()])
        self.shell.session.reap_idle.return_value = []

        def input_fn(_prompt):
            raise next(feed)

        shell = Shell(self.store, self.shell.session, input_fn=input_fn)
        shell.dock = dock
        with mock.patch("builtins.print") as printed:
            shell.loop()
        self.assertEqual(printed.call_count, 1)  # the Ctrl-D one only

    # ---- keyword routing (the box is on screen: self.shell.dock) -----------------------------
    def _radio(self, install=False, perms=True, version="0.1.0"):
        import catalogkit as tc
        from hostkit import catalog

        cat = self.store.home.parent / (self.store.home.name + "-cat")
        folder = tc.make_plugin(cat, "radio", "dev.dock.radio", version=version,
                                commands=(("radio", "Play radio", ["music", "play"]),))
        if perms:
            with open(folder / "plugin.toml", "a") as f:
                f.write('\n[capabilities]\npermissions = ["network"]\n')
        (self.store.home / "config.toml").write_text(f'[catalog]\npaths = ["{cat}"]\n')
        patch = mock.patch.object(catalog, "builtin_dir", return_value=None)
        patch.start()
        self.addCleanup(patch.stop)
        if install:
            self.store.install(folder)
        self.shell.dock = mock.Mock()
        self.shell.session.invoke.return_value = 0
        self.shell.session.stop_plugin = mock.Mock()
        self.shell.interactive = True
        self.asked = []
        self.answer = "y"

        def ask(question):
            self.asked.append(question)
            if isinstance(self.answer, BaseException):
                raise self.answer
            return self.answer

        self.shell.ask = ask
        return folder

    def _keyword_routing_runs_installed_command(self):
        self._radio(install=True)
        _, out, err = self.run_line("play music")
        self.assertEqual(out, "→ radio play music\n")
        (manifest, command, args), _ = self.shell.session.invoke.call_args
        self.assertEqual((manifest.id, command, args), ("dev.dock.radio", "radio", ["play", "music"]))
        self.shell.dock.hide.assert_called()

    def _keyword_routing_installs_after_the_question(self):
        question = "Install dev.dock.radio 0.1.0 and run it? [y/N] "
        for perms in (True, False):
            for answer, installed in (("y", True), ("n", False), ("", False), (KeyboardInterrupt(), False)):
                with self.subTest(f"permissions={perms} answer={answer!r}"):
                    self.setUp()
                    self._radio(perms=perms)
                    self.answer = answer
                    result, out, err = self.run_line("play music")
                    self.assertTrue(result)
                    self.assertIn("→ radio play music (dev.dock.radio 0.1.0, not installed)", out)
                    self.assertEqual("asks for: network" in err, perms)  # shown before the question
                    self.assertEqual(self.asked, [question])  # asked once, whatever the plugin asks for
                    self.assertEqual("dev.dock.radio" in self.store.index(), installed)
                    self.assertEqual(self.shell.session.invoke.called, installed)
        with self.subTest("no terminal to ask on: nothing installed, nothing run"):
            self.setUp()
            self._radio(perms=False)
            self.shell.interactive = False
            self.run_line("play music")
            self.assertEqual((self.asked, self.store.index()), ([], {}))
            self.shell.session.invoke.assert_not_called()
        with self.subTest("an install that fails ends at the prompt, nothing installed"):
            self.setUp()
            self._radio()
            with mock.patch.object(Store, "install", side_effect=ManifestError("boom")):
                result, out, err = self.run_line("play music")
            self.assertTrue(result)
            self.assertIn("dock: boom", err)
            self.assertEqual(self.store.index(), {})
            self.shell.session.invoke.assert_not_called()
        with self.subTest("the matched folder is installed, not a <cwd>/<id> decoy"):
            import catalogkit as tc

            self.setUp()
            self._radio(perms=False)
            decoy = self.store.home.parent / (self.store.home.name + "-cwd")
            tc.make_plugin(decoy, "dev.dock.radio", "dev.dock.radio", version="9.9.9",
                           commands=(("radio", "Decoy", ["music"]),))
            with mock.patch("src.config.paths.start_of", return_value=decoy):
                self.run_line("play music")
            self.assertEqual(self.store.index()["dev.dock.radio"]["version"], "0.1.0")
            self.assertTrue(self.shell.session.invoke.called)
        with self.subTest("a catalog plugin that changed after it was shown is refused"):
            self.setUp()
            folder = self._radio(perms=False)
            from src.commands import route as route_mod

            real = route_mod.route

            def route_then_change(*args):
                r = real(*args)
                path = folder / "plugin.toml"
                path.write_text(path.read_text().replace('version = "0.1.0"', 'version = "0.3.0"'))
                return r

            with mock.patch("src.commands.route.route", route_then_change):
                _, _, err = self.run_line("play music")
            self.assertIn("dock:", err)
            self.assertEqual((self.store.index(), self.asked), ({}, []))
            self.shell.session.invoke.assert_not_called()

    def _keyword_routing_updates_only_after_the_question(self):
        import catalogkit as tc

        for answer, version in (("n", "0.1.0"), ("y", "0.2.0")):
            with self.subTest(answer):
                self.setUp()
                self._radio(version="0.2.0", perms=False)
                other = tc.make_plugin(self.store.home.parent / "own", "radio", "dev.dock.radio",
                                       commands=(("tune", "Tune", ["tuner"]),))
                self.store.install(other)  # the id is installed, only the catalog copy has `radio`
                self.answer = answer
                _, out, _ = self.run_line("play music")
                self.assertIn("→ radio play music (update dev.dock.radio 0.1.0 → 0.2.0)", out)
                self.assertEqual(self.asked, ["Update dev.dock.radio 0.1.0 → 0.2.0 and run it? [y/N] "])
                self.assertEqual(self.store.index()["dev.dock.radio"]["version"], version)
                self.assertEqual(self.shell.session.invoke.called, answer == "y")
                self.assertEqual(self.shell.session.stop_plugin.called, answer == "y")

    def _keyword_routing_ignores_exact_names_builtins_and_no_dock(self):
        self._radio(install=True)
        with mock.patch("src.commands.route.route") as routed:
            self.run_line("radio play")  # an exact command name is run as typed
            (manifest, command, args), _ = self.shell.session.invoke.call_args
            self.assertEqual((manifest.id, command, args), ("dev.dock.radio", "radio", ["play"]))
            self.run_line("status")
            routed.assert_not_called()
        self.shell.dock = None  # the plain shell: today's error, no routing
        self.assertEqual(self.run_line("play music")[1:], ("", "dock: unknown command 'play'. Run /help.\n"))

    def _unmatched_request_goes_to_the_planner_or_lists_candidates(self):
        self._radio(install=True)
        with mock.patch("src.commands.shell.flow.cmd_do") as do:
            _, out, err = self.run_line("tell me a joke")
            do.assert_not_called()  # the planner is not installed: the error and no candidates
            self.assertEqual(err, "dock: unknown command 'tell'. Run /help.\n")
            with mock.patch("src.commands.route.planner_ready", return_value=True):
                self.run_line("tell me a joke")
            args, kwargs = do.call_args
            self.assertEqual(args[1], ["--", "tell me a joke"])
            self.assertEqual((kwargs["interactive"], kwargs["verbose"]), (True, False))
        with self.subTest("several matches: the error, then the candidates"):
            import catalogkit as tc

            tc.make_plugin(self.store.home.parent / (self.store.home.name + "-cat"), "web", "dev.dock.web",
                           commands=(("web", "Play web pages", ["play"]),))
            _, _, err = self.run_line("play")
            self.assertTrue(err.startswith("dock: unknown command 'play'"))
            self.assertEqual([l.split()[0] for l in err.splitlines()[1:]], ["radio", "web"])

    def _slash_do_hands_the_request_to_the_planner(self):
        self.shell.dock = mock.Mock()
        with mock.patch("src.commands.shell.flow.cmd_do") as do:
            self.assertIn("usage: /do <request>", self.run_line("/do")[2])
            do.assert_not_called()
            self.run_line("/do  make a zip of src")
            self.assertEqual(do.call_args[0][1], ["--", "make a zip of src"])
        self.shell.dock.hide.assert_called_once()
        with self.subTest("the status shows the planner running; Ctrl-C returns to the prompt with it idle"):
            states = []
            self.shell.dock.state = "idle"

            def interrupted(*args, **kwargs):
                states.append(self.shell.dock.state)
                raise KeyboardInterrupt

            with mock.patch("src.commands.shell.flow.cmd_do", side_effect=interrupted):
                self.assertTrue(self.run_line("/do make a zip")[0])
            self.assertEqual((states, self.shell.dock.state), (["running do"], "idle"))

    # ---- servers ----------------------------------------------------------------------------
    def _two_servers(self):
        """Two real stand-in servers dock started (ids `mine` and `theirs`); killed at the end whatever happens."""
        store = self.store
        killed = []

        def kill_all():
            reg = store.home / "servers.json"
            if reg.exists():
                for e in json.loads(reg.read_text()).values():
                    with contextlib.suppress(OSError):
                        os.killpg(e["pgid"], signal.SIGKILL)
            killed.append(1)

        self.addCleanup(kill_all)
        ports = {}
        for pid in ("dev.t.mine", "dev.t.theirs"):
            ports[pid] = free_port()
            store.install(server_plugin(store.home.parent / (store.home.name + "-src"), pid, ports[pid]), server_granted=True)
        return ports

    def _pid_of(self, pid):
        return next(e["pid"] for e in server.running(self.store) if e["id"] == pid)

    def _gone(self, pid):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        return False

    def _every_way_out_stops_the_servers_this_shell_started_and_only_those(self):
        # bug: a way out of the shell (or a /bg task's server) leaves its server running, or stops one it did not start
        from src.commands.shell import Shell

        def run(lines, final=EOFError, term=None, via_task=False, again=False):
            self.setUp()
            self._two_servers()
            session = mock.Mock()
            session.reap_idle.return_value = []
            owner = [session]  # whose invoke starts the server: the shell's session, or a /bg task's (adopted)

            def invoke(manifest, command, args):  # what a run does when the plugin has a server: start it, note it
                noted = owner[0].started_servers
                server.ensure(self.store, manifest, lambda text: None, lambda: False,
                              on_start=lambda record: noted.add(server.identity(record)))
                return 0

            session.invoke.side_effect = invoke
            # the other server is recorded and running, but this shell did not start it (an earlier one-shot run did)
            server.ensure(self.store, self.store.get("dev.t.theirs"), lambda text: None, lambda: False)
            feed = iter(lines)

            def input_fn(_prompt):
                try:
                    return next(feed)
                except StopIteration:
                    if term is not None:
                        # never signal pytest itself when the shell installed no handler
                        self.assertNotIn(signal.getsignal(term), (signal.SIG_DFL, signal.SIG_IGN))
                        os.kill(os.getpid(), term)
                    raise final from None

            shell = Shell(self.store, session, input_fn=input_fn)
            if via_task:  # a /bg task has a session of its own, adopted by the shell; it starts the server, not the shell
                owner[0] = shell.adopt(mock.Mock())
                invoke(self.store.get("dev.t.mine"), "go", [])
            mine = None

            def spy(*a, **kw):
                nonlocal mine
                mine = self._pid_of("dev.t.mine")
                if again:  # another SIGTERM while the stops run: the cleanup still finishes
                    self.assertNotIn(signal.getsignal(signal.SIGTERM), (signal.SIG_DFL, signal.SIG_IGN))
                    os.kill(os.getpid(), signal.SIGTERM)
                return real(*a, **kw)

            real = server.stop_many
            theirs = self._pid_of("dev.t.theirs")
            # a dead terminal (after SIGHUP) fails every write with EIO: the stops must not depend on a message
            dead_tty = mock.patch("builtins.print", side_effect=OSError(errno.EIO, "Input/output error"))
            with dead_tty if term is not None else mock.patch("builtins.print"), \
                    mock.patch.object(server, "stop_many", spy):
                yield shell
            self.assertIsNotNone(mine)
            self.assertTrue(self._gone(mine))
            self.assertFalse(self._gone(theirs))
            self.assertEqual([e["id"] for e in server.running(self.store)], ["dev.t.theirs"])
            self.assertEqual(shell.started_servers, set())

        cases = {"/exit": (["dev.t.mine:go", "/exit"], EOFError, None),
                 "EOF": (["dev.t.mine:go"], EOFError, None),
                 "an exception": (["dev.t.mine:go"], RuntimeError, None),
                 "SIGTERM": (["dev.t.mine:go"], EOFError, signal.SIGTERM),
                 "SIGHUP": (["dev.t.mine:go"], EOFError, signal.SIGHUP),
                 "a second SIGTERM while stopping": (["dev.t.mine:go"], EOFError, None, False, True),
                 "a /bg task's server": ([], EOFError, None, True)}
        for name, (lines, final, term, *more) in cases.items():
            with self.subTest(name):
                gen = run(lines, final, term, *more)
                shell = next(gen)
                before = {n: signal.getsignal(n) for n in (signal.SIGTERM, signal.SIGHUP)}
                expect = {"an exception": RuntimeError, "SIGTERM": SystemExit, "SIGHUP": SystemExit}.get(name)
                if expect is None:
                    self.assertEqual(shell.loop(), 0)
                else:
                    with self.assertRaises(expect):
                        shell.loop()
                self.assertEqual({n: signal.getsignal(n) for n in before}, before)  # the handlers are given back
                with self.assertRaises(StopIteration):
                    next(gen)

    def _servers_lists_and_stops_what_dock_started(self):
        # bug: /servers or `dock server` prints the wrong thing, stops an unknown id with success, or keeps the id
        # in the shell's list after it was stopped
        self.assertEqual(self.run_line("/servers"), (True, "no servers started by dock\n", ""))
        self._two_servers()
        for pid in ("dev.t.mine", "dev.t.theirs"):
            server.ensure(self.store, self.store.get(pid), lambda text: None, lambda: False)
        _, out, _ = self.run_line("/servers")
        rows = sorted(line.split() for line in out.splitlines())
        self.assertEqual([r[0] for r in rows], ["dev.t.mine", "dev.t.theirs"])
        self.assertEqual([r[4] for r in rows], ["ok", "ok"])
        self.assertEqual(rows[0][2], str(self._pid_of("dev.t.mine")))
        self.shell.started_servers.add(("dev.t.mine", 1, "lstart"))
        self.assertEqual(self.run_line("/servers stop dev.t.mine")[1:], ("stopped dev.t.mine\n", ""))
        self.assertEqual(self.shell.started_servers, set())
        self.assertEqual([e["id"] for e in server.running(self.store)], ["dev.t.theirs"])
        self.assertEqual(self.run_line("/servers stop dev.t.mine")[1:],
                         ("", "no server started by dock for dev.t.mine\n"))
        from src import main

        buf, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            codes = (main.cmd_server(self.store, ["stop", "nope"]), main.cmd_server(self.store, ["list"]),
                     main.cmd_server(self.store, ["stop"]), main.cmd_server(self.store, ["stop", "dev.t.theirs"]))
        self.assertEqual(codes, (1, 0, 2, 0))
        self.assertIn("no server started by dock for nope", err.getvalue())
        self.assertIn("stopped dev.t.theirs", buf.getvalue())
        self.assertIn("usage: dock server", err.getvalue())
        with self.subTest("help and completion know them"):
            self.assertIn("/servers", self.run_line("/help")[1])
            self.assertIn("/servers", self.shell.candidates("/ser", "/ser"))

    def _clear_redraws_through_the_dock(self):
        self.shell.dock = mock.Mock()
        self.assertTrue(self.run_line("/clear")[0])
        self.shell.dock.clear_screen.assert_called_once()

    def _tab_completes_slash_commands_and_plugin_names(self):
        self.assertEqual(self.shell.candidates("/he", "/he"), ["/help"])
        self.assertIn("/clear", self.shell.candidates("/", "/"))
        with mock.patch.object(self.store, "index", return_value={"p": {"commands": {"radio": "x"}}}):
            self.assertEqual(self.shell.candidates("ra", "ra"), ["radio"])
            self.assertNotIn("/radio", self.shell.candidates("/", "/"))
        self.assertEqual(self.shell.candidates("/plugin ", ""), ["list", "info", "install", "build", "remove", "update"])
        self.assertEqual(self.shell.candidates("/d", "/d"), ["/do"])


class BackgroundTasks(unittest.TestCase):
    """/bg, /tasks, /cancel, /fg and the exit question, with the real Tasks on fake sessions."""

    def setUp(self):
        from src.commands.shell import Shell
        from src.ui.tasks import Tasks

        self.store = mock.Mock()
        self.store.resolve.return_value = (mock.Mock(), "play")
        self.store.index.return_value = {"p": {"commands": {"radio": "x", "web": "y"}}}
        self.scripts, self.asked, self.reply = [], [], "n"

        def make(factory):
            return FakeSession(factory, self.scripts.pop(0) if self.scripts else hold_until_cancelled(0))

        session = mock.Mock()
        session.reap_idle.return_value = []
        session.running.return_value = []
        self.shell = Shell(self.store, session, ask=self._ask)
        self.shell.tasks = Tasks(FakeTerm(), make, lambda: None)
        self.shell.answer_with = lambda question: {"text": "bob"}
        self.addCleanup(self.shell.tasks.cancel_all_and_wait, 5)
        patch = mock.patch("src.commands.shell.parse_for")
        self.parse_for = patch.start()
        self.addCleanup(patch.stop)

    def _ask(self, question):
        self.asked.append(question)
        return self.reply

    def run_line(self, line):
        import contextlib
        import io

        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            result = self.shell.run_line(line)
        return result, out.getvalue() + err.getvalue()

    def test_bg_tasks_cancel_and_fg_commands(self):
        for check in (self._bg_runs_in_the_background_and_refuses_a_fifth, self._bg_without_the_interactive_terminal_or_with_bad_args,
                      self._tasks_lists_and_cancel_stops_only_the_named_task, self._fg_answers_a_waiting_task_only,
                      self._tab_completes_task_ids_and_commands):
            with self.subTest(check.__name__.strip("_")):
                self.setUp()
                check()

    def _bg_runs_in_the_background_and_refuses_a_fifth(self):
        result, out = self.run_line("/bg radio play jazz")
        self.assertTrue(result)  # the prompt is back at once
        self.assertIn("[1]", out)
        self.assertEqual(self.shell.tasks.running(), 1)
        self.store.resolve.assert_called_with("radio", help_hint="/help")
        for _ in range(3):
            self.run_line("/bg radio")
        self.assertIn("at most 4 background tasks", self.run_line("/bg radio")[1])
        self.assertEqual(self.shell.tasks.running(), 4)

    def _bg_without_the_interactive_terminal_or_with_bad_args(self):
        self.parse_for.side_effect = UsageError("needs a station")
        self.assertIn("needs a station", self.run_line("/bg radio")[1])  # shown now, nothing started
        self.assertEqual(self.shell.tasks.list(), [])
        self.assertIn("usage: /bg", self.run_line("/bg")[1])
        self.shell.tasks = None
        self.assertIn("background tasks need the interactive terminal", self.run_line("/bg radio")[1])
        self.assertIn("background tasks need the interactive terminal", self.run_line("/tasks")[1])

    def _tasks_lists_and_cancel_stops_only_the_named_task(self):
        self.assertIn("no background tasks", self.run_line("/tasks")[1])
        self.run_line("/bg radio play")
        self.run_line("/bg web serve")
        listing = self.run_line("/tasks")[1]
        self.assertRegex(listing, r"1\s+running\s+\d+s\s+radio play")
        self.assertRegex(listing, r"2\s+running\s+\d+s\s+web serve")
        status = self.run_line("/status")[1]  # the plugins of the tasks are running too
        self.assertRegex(status, r"\[1\]\s+running\s+background task: radio play")
        self.assertNotIn("no plugins running", status)
        self.assertIn("no task 9", self.run_line("/cancel 9")[1])
        self.assertIn("usage: /cancel", self.run_line("/cancel x")[1])
        self.run_line("/cancel 1")
        self.assertTrue(wait_until_fast(lambda: self.shell.tasks.find(1).state == "cancelled"))
        self.assertEqual(self.shell.tasks.find(2).state, "running")

    def _fg_answers_a_waiting_task_only(self):
        got = []
        self.scripts.append(lambda ui, s: got.append(ui.prompt_user({"prompt": "name? "})) or 0)
        self.run_line("/bg radio")
        self.run_line("/bg web")
        self.assertTrue(wait_until_fast(lambda: self.shell.tasks.question(1) is not None))
        self.assertIn("task 2 is not waiting for input", self.run_line("/fg 2")[1])
        self.assertIn("no task 7", self.run_line("/fg 7")[1])
        self.run_line("/fg 1")
        self.assertTrue(wait_until_fast(lambda: self.shell.tasks.find(1).state == "done"))
        self.assertEqual(got, [{"text": "bob"}])

    def _tab_completes_task_ids_and_commands(self):
        self.run_line("/bg radio")
        self.assertEqual(self.shell.candidates("/cancel ", ""), ["1"])
        self.assertEqual(self.shell.candidates("/bg ra", "ra"), ["radio"])
        self.assertTrue({"/bg", "/tasks", "/cancel", "/fg"} <= set(self.shell.candidates("/", "/")))

    def test_exit_with_running_tasks_asks_first_and_the_loop_never_leaves_one_behind(self):
        self.run_line("/bg radio")
        for line in ("/exit", "/quit"):  # n: back to the prompt
            self.assertTrue(self.run_line(line)[0])
        self.assertEqual(self.asked[0], "1 task running, exit anyway? [y/N] ")
        self.assertEqual(self.shell.tasks.running(), 1)
        self.run_line("/bg web")
        self.reply = "y"
        self.assertFalse(self.run_line("/exit")[0])
        self.assertEqual(self.asked[-1], "2 tasks running, exit anyway? [y/N] ")
        feed = iter([EOFError(), EOFError(), EOFError()])  # Ctrl-D asks too: Ctrl-C (= no), n, then y
        answers = iter([KeyboardInterrupt(), "n", "y"])
        alive = []

        def ask(question):
            alive.append(self.shell.tasks.running())
            answer = next(answers)
            if isinstance(answer, BaseException):
                raise answer
            return answer

        def input_fn(_prompt):
            raise next(feed)

        self.reply = None
        self.shell.ask = ask
        self.shell.input_fn = input_fn
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.shell.loop(), 0)
        self.assertEqual(alive, [2, 2, 2])  # a Ctrl-C at the question left the loop running with its tasks
        self.assertEqual(self.shell.tasks.running(), 0)  # the loop's finally cancelled and waited
        self.assertEqual({t.state for t in self.shell.tasks.list()}, {"cancelled"})
        self.assertIn("stopping 2 tasks…", out.getvalue())
        self.assertNotIn("did not stop", out.getvalue())
        self.shell.session.close.assert_called_once()

        with self.subTest("a task that ignores the cancel is named when the shell leaves"):
            self.setUp()
            stuck = threading.Event()
            self.addCleanup(stuck.set)
            self.scripts.append(lambda ui, s: stuck.wait(5) and 0)
            self.run_line("/bg radio")
            self.assertTrue(wait_until_fast(lambda: self.shell.tasks.find(1).session.begun))
            self.shell.input_fn = lambda _prompt: "/exit"
            self.reply = "y"
            out, err = io.StringIO(), io.StringIO()
            with (contextlib.redirect_stdout(out), contextlib.redirect_stderr(err),
                  mock.patch("src.commands.shell.CANCEL_GRACE", -0.9)):  # the wait is 0.1 s
                self.assertEqual(self.shell.loop(), 0)
            self.assertIn("stopping 1 task…", out.getvalue())
            self.assertIn("dock: task 1 did not stop", err.getvalue())
            self.shell.session.close.assert_called_once()  # the shell's own plugins are still stopped

if __name__ == "__main__":
    unittest.main()
