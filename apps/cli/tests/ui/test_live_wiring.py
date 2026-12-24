"""How live mode is wired in: Session, one-shot runs and the shell choose the renderer and own the Terminal (R14, R17)."""

import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src import main
from src.commands import shell
from hostkit.store import Store
from src.ui import live as shell_live
from src.ui.dock import Dock
from src.ui.ui import PlainUI

sys.path.insert(0, str(ROOT / "tests" / "tui"))
from faketerm import FakeTerm as DrawTerm
from fakesession import FakeSession, wait_until


class FakeTerminal:
    instances = []
    dims = (80, 24)

    def __init__(self, *a, **k):
        self.calls = []
        self.lock = threading.RLock()
        FakeTerminal.instances.append(self)

    def write(self, s):
        pass

    def size(self):
        return self.dims

    def install(self):
        self.calls.append("install")

    def close(self):
        self.calls.append("close")


class OneShot(unittest.TestCase):
    def setUp(self):
        FakeTerminal.instances.clear()
        self.run_args = []
        patches = [
            mock.patch.object(main, "Terminal", FakeTerminal),
            mock.patch.object(main, "Store"),
            mock.patch.object(main, "parse_for"),
            mock.patch.object(main.isolation, "sweep"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        main.Store.return_value.resolve.return_value = (mock.Mock(), "cmd")
        main.Store.return_value.config.return_value = {}  # no config.toml: no [paths]

    def run_main(self, live, result=0):
        def fake_run(*args, **kwargs):
            self.run_args.append(kwargs)
            self.run_calls_seen = list(FakeTerminal.instances[0].calls) if FakeTerminal.instances else None
            if isinstance(result, BaseException):
                raise result
            return result

        with (
            mock.patch.object(main, "live_mode", return_value=live),
            mock.patch.object(main.lifecycle, "run", side_effect=fake_run),
        ):
            return main.main(["cmd"])

    def test_the_terminal_is_closed_on_ctrl_c_and_the_exit_code_is_unchanged(self):
        self.assertEqual(self.run_main(True, KeyboardInterrupt()), 130)
        self.assertEqual(FakeTerminal.instances[0].calls, ["install", "close"])


class ShellStart(unittest.TestCase):
    def setUp(self):
        FakeTerminal.instances.clear()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name))
        self.shells = []

        def fake_loop(shell_self):
            self.shells.append(shell_self)
            return 0

        for p in (
            mock.patch.object(shell, "Terminal", FakeTerminal),
            mock.patch.object(shell.Shell, "loop", fake_loop),
            mock.patch.object(shell.isolation, "sweep"),
        ):
            p.start()
            self.addCleanup(p.stop)

    def start(self, live, tty):
        with (
            mock.patch.object(shell, "live_mode", return_value=live),
            mock.patch.object(shell.sys.stdin, "isatty", return_value=tty),
        ):
            return shell.start(self.store, False)

    def test_the_dock_editor_and_background_tasks_are_wired_into_the_shell(self):
        for dims in ((80, 24), (19, 24)):
            with self.subTest(dims), mock.patch.object(FakeTerminal, "dims", dims):
                self.start(True, True)
                sh = self.shells[-1]
                self.assertIsInstance(sh.dock, Dock)  # even on a tiny terminal
                self.assertIs(sh.input_fn.__self__.dock, sh.dock)
                self.assertEqual(sh.input_fn.__self__.complete("pl", "pl"), ["plugin"])
                self.assertIs(sh.dock.tasks, sh.tasks)  # one registry: the shell's commands, the box's areas
                self.assertIsNotNone(sh.tasks)
        with self.subTest("a task's question is asked by the live UI, a prompt, a form or a pick"):
            for method, handler in (("prompt_user", "prompt_user"), ("form", "form"), ("pick", "pick")):
                with mock.patch.object(shell_live.LiveUI, handler, return_value={"text": "x"}) as asked:
                    self.assertEqual(sh.answer_with({"method": method, "params": {"p": 1}}), {"text": "x"})
                asked.assert_called_once_with({"p": 1})
        with self.subTest("a task gets a session of its own, on the shell's store"):
            with mock.patch.object(shell, "Session") as session:
                sh.tasks._make(lambda pid: None)
            session.assert_called_once()
            self.assertIs(session.call_args.args[0], self.store)
            self.assertIs(session.call_args.kwargs["verbose"], False)
        with self.subTest("a notice (an image build) keeps the box intact, or becomes the line of the task that caused it"):
            term = DrawTerm()
            sh.dock.term = term
            sh.dock.draw("> ", [""], 0)
            self.store.notice("dock: from the shell \x1b[2J")
            screen = term.screen()
            self.assertTrue(any("dock: from the shell" in x for x in screen))
            self.assertFalse(any("╭" in x or "\x1b" in x for x in screen))  # no box fragment, nothing injected
            sh.dock.draw("> ", [""], 0)
            self.assertEqual(sum("╭" in x for x in term.screen()), 1)
            before = term.screen()
            sh.tasks._make = lambda factory: FakeSession(
                factory, lambda ui, s: self.store.notice("dock: building image x …") or 0)
            task = sh.tasks.start("radio", object(), "play", [])
            self.assertTrue(wait_until(lambda: not task.active()))
            self.assertIn("[1] dock: building image x …", sh.tasks.take_lines())
            self.assertEqual(term.screen(), before)  # nothing was written to the terminal behind the box
        with self.subTest("a change in a task wakes the live area of the run in the foreground"):
            ui = sh.session.ui_factory("p")
            self.assertFalse(ui._dirty)
            sh.tasks._on_change()
            self.assertTrue(ui._dirty)

    def test_a_running_plugins_frame_ends_with_the_status_line_saying_running(self):
        self.start(True, True)
        sh = self.shells[0]
        term = DrawTerm()
        sh.dock.term = term
        sh.dock.state = "running echo"
        sh.dock._cwd = lambda: "/w"  # a long folder would push the state off the line
        ui = sh.session.ui_factory("p")
        ui.term, ui._region = term, shell_live.LiveRegion(term.write, lambda: term.size()[0])
        ui.out_is_tty = True
        with ui._cv:
            ui._frame()
        self.assertIn("running echo", term.screen()[-1])

    def test_a_plugin_run_hides_the_box_then_the_box_returns(self):
        term = DrawTerm()
        dock = Dock(term, lambda: "/w")
        seen = []

        def invoke(manifest, command, args):
            seen.append((dock.state, [x for x in term.screen() if x]))
            return 0

        session = mock.Mock()
        session.invoke.side_effect = invoke
        sh = shell.Shell(self.store, session)
        sh.dock = dock
        sh.store = mock.Mock()
        sh.store.resolve.return_value = (mock.Mock(), "cmd")
        sh.store.index.return_value = {"p": {"commands": {"echo": "says hi"}}}  # `echo` is an installed command
        dock.draw("> ", [""], 0)
        self.assertTrue(sh.run_line("echo hi"))
        self.assertEqual(seen, [("running echo", [])])
        self.assertEqual(dock.state, "idle")
        dock.draw("> ", [""], 0)
        self.assertIn("idle", term.screen()[-1])

    def test_without_live_mode_the_line_based_shell_runs_unchanged(self):
        self.assertEqual(self.start(False, True), 0)
        self.assertEqual(FakeTerminal.instances, [])
        self.assertIsNone(self.shells[0].dock)
        [sh] = self.shells
        self.assertIsInstance(sh.session.ui_factory("p"), PlainUI)
        self.assertIs(sh.input_fn, input)


if __name__ == "__main__":
    unittest.main()
