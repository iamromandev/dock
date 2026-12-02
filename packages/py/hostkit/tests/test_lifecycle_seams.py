"""Session behaviour seen through the UI it builds per plugin, and its cwd. Run `make test`."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import dockenv
from hostkit import process, server
from hostkit.lifecycle import Session
from hostkit.store import Store


class RecordingUI:
    """A UI that keeps what it is told, to show where a Session sends its output."""

    def __init__(self, plugin_id, events):
        self.plugin_id = plugin_id
        self.events = events

    def output(self, p):
        self.events.append((self.plugin_id, "output", p.get("text")))

    def log(self, p):
        self.events.append((self.plugin_id, "log", p.get("message")))

    def bar(self, p):
        self.events.append((self.plugin_id, "bar", p.get("percent")))

    def table(self, p):
        self.events.append((self.plugin_id, "table", p.get("id")))

    def panel(self, p):
        self.events.append((self.plugin_id, "panel", p.get("id")))

    def clear(self, p):
        self.events.append((self.plugin_id, "clear", p.get("id")))

    def form(self, p):
        self.events.append((self.plugin_id, "form", p.get("title")))
        return {"eof": True}

    def begin(self):
        self.events.append((self.plugin_id, "begin", None))

    def end(self):
        self.events.append((self.plugin_id, "end", None))

    def prompt_user(self, p):
        self.events.append((self.plugin_id, "prompt", p.get("prompt")))
        return {"eof": True}

    def warn(self, message):
        self.events.append((self.plugin_id, "warn", message))

    def handlers(self):
        return {
            "output": self.output,
            "log": self.log,
            "bar": self.bar,
            "table": self.table,
            "panel": self.panel,
            "clear": self.clear,
            "prompt_user": self.prompt_user,
            "form": self.form,
        }


PLUGINS = (ROOT / "tests" / "fixtures" / "uiprobe", ROOT / "tests" / "fixtures" / "pidprobe")


class SessionSeams(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        dockenv.prebuild_plugins(*PLUGINS)

    def setUp(self):
        self.store = Store(dockenv.make_home("dock-seams-", *PLUGINS))
        self.events = []
        self.made = []

    def session(self):
        session = Session(self.store, self.make_ui)
        self.addCleanup(session.close)
        return session

    def make_ui(self, plugin_id):
        self.made.append(plugin_id)
        return RecordingUI(plugin_id, self.events)

    def test_warnings_go_through_the_ui(self):
        def stuck(session):
            manifest = self.store.get("dev.dock.uiprobe")
            proc = session.start(manifest, session._ui(manifest.id))
            proc.pending.add(99)  # an answer that never comes
            session._stop_unresponsive()

        def interrupted(session):
            session._interrupted(session._ui("dev.dock.uiprobe"))

        cases = (
            ("stuck plugin", stuck, "did not stop on cancel; stopped it"),
            ("interrupt notice", interrupted, "interrupted, cancelling…"),
        )
        for name, act, message in cases:
            with self.subTest(name):
                self.events.clear()
                act(self.session())
                self.assertIn(("dev.dock.uiprobe", "warn", message), self.events)


class InvokeInputs(unittest.TestCase):
    """No runtime needed: a flow hands ready-made inputs to a running plugin and gets the whole result back."""

    class FakeProc:
        def __init__(self, result):
            self.result = result
            self.sent = []
            self.handlers = {}

        def alive(self):
            return True

        def send_request(self, method, params):
            self.sent.append((method, params))
            return 1

        def wait_for(self, invoke_id, method, timeout=None):
            if isinstance(self.result, BaseException):
                raise self.result
            return self.result

    def session_with(self, result):
        session = Session(Store(Path(tempfile.mkdtemp(prefix="dock-seams-inputs-"))), lambda _id: RecordingUI("p", []))
        manifest = mock.Mock(id="p", permissions=[])
        proc = self.FakeProc(result)
        session.commands["p"] = proc
        return session, manifest, proc

    def test_plugin_error_propagates(self):
        session, manifest, _ = self.session_with(process.PluginError("boom"))
        with self.assertRaises(process.PluginError):
            session.invoke_inputs(manifest, "go", {})
        with self.subTest("a cancel that comes while the late messages are drained still stops the run"):
            session, manifest, proc = self.session_with({"exit_code": 0})
            pumps = []

            def pump(timeout):
                pumps.append(timeout)
                if len(pumps) == 2:  # the first call of the second drain
                    session.cancel()
                return False

            with mock.patch.object(session.hub, "pump", side_effect=pump):
                result = session.invoke_inputs(manifest, "go", {})
            self.assertEqual((result, proc.sent), ({"exit_code": 130}, []))  # cancelled, and no request was sent

    def session_to_start(self, **manifest_kw):
        """A session with no running plugin, whose start() hands out a fake one."""
        session, manifest, proc = self.session_with({"exit_code": 0})
        manifest.configure_mock(**manifest_kw)
        session.commands.clear()
        session.events = []
        session.ui_factory = lambda _id: RecordingUI("p", session.events)
        patcher = mock.patch.object(Session, "start", return_value=proc)
        self.start = patcher.start()
        self.addCleanup(patcher.stop)
        return session, manifest

    def test_no_server_table_means_no_health_check_and_no_socket(self):
        # bug: every plugin pays a health check, or a socket, before it starts
        session, manifest = self.session_to_start(server=None)
        with mock.patch.object(server, "healthy") as healthy, mock.patch("socket.create_connection") as sock:
            result = session.invoke_inputs(manifest, "go", {})
        self.assertEqual(result, {"exit_code": 0})
        healthy.assert_not_called()
        sock.assert_not_called()
        self.assertEqual(session.started_servers, set())

    def test_server_started_is_remembered(self):
        # bug: the session forgets which servers it started
        session, manifest = self.session_to_start()
        record = {"id": "p", "pid": 42, "lstart": "Mon Jan  1 00:00:00 2026"}

        def started(store, m, notice, cancelled, on_start=None):  # ensure tells the session the moment it is recorded
            on_start(record)
            return record

        with mock.patch.object(server, "ensure", side_effect=started) as ensure:
            session.invoke_inputs(manifest, "go", {})
        self.assertEqual(session.started_servers, {("p", 42, "Mon Jan  1 00:00:00 2026")})
        self.assertIs(ensure.call_args.args[1], manifest)

    def test_a_server_error_is_exit_1_and_the_plugin_is_not_started(self):
        # bug: the plugin starts without its server, or the error is lost
        session, manifest = self.session_to_start()
        with mock.patch.object(server, "ensure", side_effect=server.ServerError("dock: no server")):
            result = session.invoke_inputs(manifest, "go", {})
        self.assertEqual(result, {"exit_code": 1})
        self.start.assert_not_called()
        self.assertIn(("p", "warn", "dock: no server"), session.events)


class InvokeBracketsTheUI(unittest.TestCase):
    """No runtime needed: a run's live areas are frozen (ui.end) on every way out of Session.invoke."""

    def run_invoke(self, outcome):
        events = []
        session = Session(Store(Path(tempfile.mkdtemp(prefix="dock-seams-ui-"))), lambda _id: RecordingUI("p", events))

        def fake_invoke(*args):
            events.append(("plugin", "invoke", None))
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        with mock.patch.object(Session, "_invoke", side_effect=fake_invoke):
            try:
                code = session.invoke(mock.Mock(id="p"), "go", [])
            except BaseException as e:
                code = type(e)
        return code, [kind for _, kind, _ in events]

    def test_end_runs_when_the_plugin_fails(self):
        code, kinds = self.run_invoke(process.PluginError("boom"))
        self.assertEqual((code, kinds), (1, ["begin", "invoke", "warn", "end"]))


if __name__ == "__main__":
    unittest.main()
