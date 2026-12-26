"""Session behaviour seen through the UI it builds per plugin, and its cwd. Run `make test`."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import dockenv
from hostkit import isolation, process, server
from hostkit.lifecycle import Session
from hostkit.mesh import pull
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


PLUGINS = tuple(ROOT / "tests" / "fixtures" / name for name in ("uiprobe", "pidprobe", "picker"))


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

    def test_picked_files_are_the_in_folder_of_the_run_and_stay_out_of_the_plugin_log(self):
        # bug: in_dir names a host folder that is not mounted, or the start line in the log tells the picked path
        folder = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="dock-seams-picked-"))).resolve()
        (folder / "film.mp4").write_text("film")
        session = self.session()
        session.picked = (isolation.Picked(str(folder / "film.mp4"), "film.mp4"),)
        result = session.invoke_inputs(self.store.get("dev.dock.picker"), "read", {"video": "film.mp4"})
        self.assertEqual(result, {"exit_code": 0})
        said = json.loads(next(text for _, kind, text in self.events if kind == "output"))
        self.assertEqual((said["in_dir"], said["files"]), ("/dock/in", {"film.mp4": "film"}))
        log = self.store.log_path("dev.dock.picker").read_text()
        self.assertIn("(1 picked file)", log)
        self.assertNotIn(folder.name, log)
        self.assertNotIn("film.mp4", log)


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
        session = Session(
            Store(Path(tempfile.mkdtemp(prefix="dock-seams-inputs-"))), lambda _id: RecordingUI("p", [])
        )
        manifest = mock.Mock(id="p", permissions=[], uses_servers=())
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
            self.assertEqual(
                (result, proc.sent), ({"exit_code": 130}, [])
            )  # cancelled, and no request was sent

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

        def started(
            store, m, notice, cancelled, on_start=None, prefetch=None
        ):  # ensure tells the session the moment it is recorded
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

    def with_deps(self, deps, **manifest_kw):
        session, manifest = self.session_to_start(uses_servers=("d1", "d2"), **manifest_kw)
        session.store = mock.Mock(
            home=Path(self.enterContext(tempfile.TemporaryDirectory(prefix="dock-seams-home-")))
        )  # no routes
        session.store.get.side_effect = lambda pid: deps[pid]
        return session, manifest

    def test_used_servers_are_ensured_in_order_before_the_own_server(self):
        # bug: a plugin starts before the servers it calls, or they start in the wrong order
        d1, d2 = mock.Mock(server=mock.Mock(local_only=False)), mock.Mock(server=mock.Mock(local_only=False))
        session, manifest = self.with_deps({"d1": d1, "d2": d2})
        with mock.patch.object(server, "ensure") as ensure, mock.patch.object(pull, "prefetch") as prefetch:
            result = session.invoke_inputs(manifest, "go", {})
            # bug: a server start without the weight copy (a dependency's or the plugin's own)
            for c in ensure.call_args_list:
                c.kwargs["prefetch"](c.args[1])
        self.assertEqual(result, {"exit_code": 0})
        self.assertEqual([c.args[1] for c in ensure.call_args_list], [d1, d2, manifest])
        self.assertEqual([c.args[1] for c in prefetch.call_args_list], [d1, d2, manifest])
        for c in prefetch.call_args_list:
            self.assertIs(c.args[0], session.store)
            self.assertEqual(c.args[3](), session.store.weights_timeout())
            self.assertIs(c.kwargs["cancelled"](), session.cancelled)

    def test_missing_or_ungranted_dependency_is_exit_1_and_the_plugin_is_not_started(self):
        # bug: the plugin starts although a server it needs is not installed or not approved
        from hostkit.manifest import ManifestError

        cases = (
            (
                "missing",
                ManifestError("d1 is not installed"),
                True,
                "needs d1; install it with: dock plugin install d1",
            ),
            ("broken", ManifestError("d1: bad manifest"), True, "d1: bad manifest"),
            ("no server", mock.Mock(server=None), True, "d1 has no server"),
            (
                "ungranted",
                mock.Mock(server=mock.Mock(local_only=False)),
                False,
                "d1's server is not approved; reinstall it: dock plugin install d1",
            ),
        )
        for name, dep, granted, message in cases:
            with self.subTest(name):
                session, manifest = self.session_to_start(uses_servers=("d1",))
                session.store = mock.Mock(
                    home=Path(self.enterContext(tempfile.TemporaryDirectory(prefix="dock-seams-home-")))
                )
                session.store.server_granted.return_value = granted
                session.store.index.return_value = {} if name == "missing" else {"d1": {}}
                if isinstance(dep, Exception):
                    session.store.get.side_effect = dep
                else:
                    session.store.get.return_value = dep
                with mock.patch.object(server, "ensure") as ensure:
                    result = session.invoke_inputs(manifest, "go", {})
                self.assertEqual(result, {"exit_code": 1})
                ensure.assert_not_called()
                self.start.assert_not_called()
                self.assertIn(("p", "warn", message), session.events)

    def test_an_unapproved_own_server_is_named_before_the_plugin_runs(self):
        # bug: dock silently skipped starting a plugin's own unapproved server and the plugin's error pointed elsewhere
        for granted, warned in ((False, True), (True, False)):
            with self.subTest(granted=granted):
                session, manifest = self.session_to_start(
                    uses_servers=(), id="dev.dock.music", server=object()
                )
                session.store = mock.Mock()
                session.store.server_granted.return_value = granted
                with mock.patch.object(server, "ensure"):
                    result = session.invoke_inputs(manifest, "go", {})
                self.assertEqual(result, {"exit_code": 0})  # it may use a server elsewhere (an env URL)
                message = (
                    "dev.dock.music's server is not approved, so dock did not start it; "
                    "to approve it: dock plugin install dev.dock.music"
                )
                self.assertEqual(("p", "warn", message) in session.events, warned)

    def test_a_reused_live_process_still_gets_its_servers_ensured(self):
        # bug: a dep or own server that died after the first run is not restarted while the plugin process lives
        d1, d2 = mock.Mock(server=mock.Mock(local_only=False)), mock.Mock(server=mock.Mock(local_only=False))
        session, manifest = self.with_deps({"d1": d1, "d2": d2})
        session.commands["p"] = self.FakeProc({"exit_code": 0})
        with mock.patch.object(server, "ensure") as ensure:
            result = session.invoke_inputs(manifest, "go", {})
        self.assertEqual(result, {"exit_code": 0})
        self.assertEqual([c.args[1] for c in ensure.call_args_list], [d1, d2, manifest])
        self.start.assert_not_called()

    def test_a_dependency_server_error_is_exit_1_and_the_plugin_is_not_started(self):
        # bug: the plugin runs although a server it calls failed to start
        session, manifest = self.with_deps(
            {"d1": mock.Mock(server=mock.Mock(local_only=False)), "d2": mock.Mock(server=mock.Mock(local_only=False))}
        )
        with mock.patch.object(server, "ensure", side_effect=server.ServerError("no d1 server")) as ensure:
            result = session.invoke_inputs(manifest, "go", {})
        self.assertEqual(result, {"exit_code": 1})
        self.assertEqual(ensure.call_count, 1)
        self.start.assert_not_called()
        self.assertIn(("p", "warn", "no d1 server"), session.events)

    def test_a_dependency_server_started_is_remembered(self):
        # bug: a dep server started by this session is not recorded, so it is never stopped
        d1, d2 = mock.Mock(server=mock.Mock(local_only=False)), mock.Mock(server=mock.Mock(local_only=False))
        session, manifest = self.with_deps({"d1": d1, "d2": d2})
        record = {"id": "d1", "pid": 7, "lstart": "Mon Jan  1 00:00:00 2026"}

        def started(store, m, notice, cancelled, on_start=None, prefetch=None):
            if m is d1:
                on_start(record)

        with mock.patch.object(server, "ensure", side_effect=started):
            session.invoke_inputs(manifest, "go", {})
        self.assertEqual(session.started_servers, {("d1", 7, "Mon Jan  1 00:00:00 2026")})

    def test_interrupt_during_a_dependency_ensure_stops_before_the_plugin_starts(self):
        # bug: Ctrl-C while a dep server starts still launches the plugin
        session, manifest = self.with_deps(
            {"d1": mock.Mock(server=mock.Mock(local_only=False)), "d2": mock.Mock(server=mock.Mock(local_only=False))}
        )
        with mock.patch.object(server, "ensure", side_effect=KeyboardInterrupt):
            result = session.invoke_inputs(manifest, "go", {})
        self.assertEqual(result, {"exit_code": 130})
        self.start.assert_not_called()


class InvokeBracketsTheUI(unittest.TestCase):
    """No runtime needed: a run's live areas are frozen (ui.end) on every way out of Session.invoke."""

    def run_invoke(self, outcome):
        events = []
        session = Session(
            Store(Path(tempfile.mkdtemp(prefix="dock-seams-ui-"))), lambda _id: RecordingUI("p", events)
        )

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
