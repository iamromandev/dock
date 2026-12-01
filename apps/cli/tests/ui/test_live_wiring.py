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

    def test_the_editor_completes_with_the_shells_candidates(self):
        self.start(True, True)
        editor = self.shells[0].input_fn.__self__
        self.assertEqual(editor.complete("pl", "pl"), ["plugin"])

    def test_the_dock_is_wired_into_shell_and_editor_even_on_a_tiny_terminal(self):
        for dims in ((80, 24), (19, 24)):
            with mock.patch.object(FakeTerminal, "dims", dims):
                self.start(True, True)
            sh = self.shells[-1]
            self.assertIsInstance(sh.dock, Dock)
            self.assertIs(sh.input_fn.__self__.dock, sh.dock)

    def test_a_running_plugins_frame_ends_with_the_status_line_saying_running(self):
        self.start(True, True)
        sh = self.shells[0]
        term = DrawTerm()
        sh.dock.term = term
        sh.dock.state = "running echo"
        ui = sh.session.ui_factory("p")
        ui.term, ui._region = term, shell_live.LiveRegion(term.write, lambda: term.size()[0])
        ui.out_is_tty = True
        with ui._cv:
            ui._frame()
        self.assertIn("running echo", term.screen()[-1])

    def test_a_plugin_run_hides_the_box_and_shows_running_in_the_status_then_the_box_returns(self):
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
