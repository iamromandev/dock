"""A Session with a mesh route: the routed server is not started here, a forwarder runs instead."""

from unittest import mock

import pytest
from hostkit import approve, isolation, server
from hostkit.lifecycle import Session
from hostkit.mesh import forward
from hostkit.mesh.peers import Peer, Peers
from hostkit.mesh.routes import Routes
from hostkit.mesh.wire import MeshError
from hostkit.process import PluginError
from test_forward import exchange, free_port, lan  # noqa: F401  (lan is a fixture)
from test_lifecycle_seams import RecordingUI

DEP = "dev.dock.news"


class FakeProc:
    handlers: dict = {}

    def alive(self):
        return True

    def send_request(self, method, params):
        return 1

    def wait_for(self, invoke_id, method, timeout=None):
        return {"exit_code": 0}


@pytest.fixture
def run(store):
    """invoke a plugin that uses DEP's server; returns (result, session, events, ensure mock, ensure_forward mock)."""

    def go(route=None, forward_error=None, granted=False):
        if route and Peers(store).get(route) is None:
            pair(store, route)
        Routes(store).set("news", route, "fp-mini") if route else Routes(store).unset("news")
        events = []
        session = Session(store, lambda pid: RecordingUI(pid, events))
        manifest = mock.Mock(id="p", permissions=[], uses_servers=(DEP,), server=None)
        dep = mock.Mock(server=mock.Mock(port=8123, local_only=False))
        fwd = mock.Mock(alive=True)
        with (
            mock.patch.object(Session, "start", return_value=FakeProc()),
            mock.patch.object(store, "get", return_value=dep),
            mock.patch.object(store, "server_granted", return_value=granted) as granted_check,
            mock.patch.object(server, "ensure") as ensure,
            mock.patch.object(
                forward, "ensure_forward", side_effect=forward_error, return_value=fwd
            ) as fwd_ensure,
        ):
            result = session.invoke_inputs(manifest, "go", {})
        return type(
            "R",
            (),
            {
                "result": result,
                "session": session,
                "events": events,
                "ensure": ensure,
                "fwd_ensure": fwd_ensure,
                "fwd": fwd,
                "dep": dep,
                "manifest": manifest,
                "granted": granted_check,
            },
        )

    return go


def test_a_routed_server_is_forwarded_not_started_and_an_unrouted_one_is_unchanged(run):
    # bug: a route still starts (or demands a grant for) the local server, or no route stops starting it
    routed = run(route="mini")
    assert routed.result == {"exit_code": 0}
    assert [c.args[1] for c in routed.ensure.call_args_list] == [
        routed.manifest
    ]  # only the plugin's own server
    routed.granted.assert_not_called()
    args = routed.fwd_ensure.call_args
    assert args.args[1:4] == ("p", "news", 8123)  # plugin that uses it, server name, the plugin's own port
    assert routed.session.forwards == {}  # stopped when the run ended, not kept for the session
    routed.fwd.stop.assert_called_once()
    routed.session.close()
    routed.fwd.stop.assert_called_once()
    local = run(route=None, granted=True)
    local.fwd_ensure.assert_not_called()
    assert (
        local.result == {"exit_code": 0}
        and [c.args[1] for c in local.ensure.call_args_list] == [local.dep, local.manifest]
        and local.session.forwards == {}
    )
    assert run(route=None).result == {"exit_code": 1}  # not approved and not routed: refused as before


def test_a_route_that_cannot_be_used_stops_the_run_with_the_reason_and_starts_nothing(run):
    # bug: a failed route is swallowed and the plugin runs against nothing, or against a local copy
    out = run(route="mini", forward_error=MeshError("mini is unreachable, so news cannot run there"))
    assert out.result == {"exit_code": 1}
    assert ("p", "warn", "mini is unreachable, so news cannot run there") in out.events
    out.ensure.assert_not_called()  # the dependency's own start was skipped and the failure came before the plugin's
    assert out.session.forwards == {}


def test_the_llm_container_gets_the_forwarded_url_only_when_llm_is_routed(store):
    # bug: DOCK_LLM_URL is set without a route (breaks local Ollama), or not set with one
    llm = mock.Mock(id="dev.dock.llm")
    seen = []

    def stop(*args, **kw):
        seen.append(kw.get("extra_env"))
        raise RuntimeError("stop")

    for route in (None, "mini"):
        if route:
            Routes(store).set("llm", route, "fp")
        session = Session(store, lambda pid: RecordingUI(pid, []))
        with (
            mock.patch.object(isolation, "prepare", side_effect=stop),
            mock.patch.object(forward, "ensure_forward", return_value=mock.Mock()) as fwd_ensure,
            pytest.raises(RuntimeError, match="stop"),
        ):
            session.start(llm, RecordingUI("dev.dock.llm", []))
        assert fwd_ensure.call_count == (1 if route else 0)
        if route:  # no plugin id: who may use the route was settled per caller, before the run
            assert fwd_ensure.call_args.args[1:4] == (None, "llm", forward.LLM_FORWARD_PORT)
    assert seen == [None, {"DOCK_LLM_URL": "http://host.docker.internal:11534"}]


def pair(store, name="mini", fp="fp-mini", port=1):
    Peers(store).add(Peer(name=name, fingerprint=fp, address="127.0.0.1", port=port, proto=1))


def llm_session(store, interactive=False):
    events = []
    approver = approve.Approver(False, interactive, lambda _q: "y")
    return Session(store, lambda pid: RecordingUI(pid, events), approver=approver), events


def test_llm_consent_is_per_calling_plugin_and_checked_on_every_chat(store):
    # bug: one yes recorded for dev.dock.llm lets every plugin with the llm permission use the routed llm
    pair(store)
    Routes(store).set("llm", "mini", "fp-mini")
    Routes(store).allow("dev.dock.a", "mini", "llm", "fp-mini")
    session, events = llm_session(store)
    a = mock.Mock(id="dev.dock.a", permissions=["llm"], uses_servers=(), server=None)
    b = mock.Mock(id="dev.dock.b", permissions=["llm"], uses_servers=(), server=None)
    with mock.patch.object(Session, "start", return_value=FakeProc()) as start:
        assert session.invoke_inputs(a, "go", {}) == {"exit_code": 0}
        assert session.invoke_inputs(b, "go", {}) == {"exit_code": 1}  # not asked for: no terminal
    assert start.call_count == 1 and any(
        e[:2] == ("dev.dock.b", "warn") and "dev.dock.b" in e[2] for e in events
    )
    with mock.patch.object(
        session, "_llm"
    ) as broker:  # a chat of b that got past the start (a flow's other step)
        assert session._handlers(FakeProc(), a, RecordingUI("a", []))["llm.chat"]({"text": "x"})
        with pytest.raises(PluginError, match=r"dev\.dock\.b has not been allowed"):
            session._handlers(FakeProc(), b, RecordingUI("b", []))["llm.chat"]({"text": "x"})
    broker.return_value.submit.assert_called_once()


@pytest.mark.parametrize("consented", [False, True])
def test_a_direct_llm_run_with_an_unusable_route_is_exit_1_not_a_crash(store, consented):
    # bug: the MeshError of the forwarder start escapes `dock llm chat` as a traceback
    pair(store, port=free_port())  # nothing listens there: the peer is unreachable
    Routes(store).set("llm", "mini", "fp-mini")
    if consented:
        Routes(store).allow("dev.dock.llm", "mini", "llm", "fp-mini")
    session, events = llm_session(store)
    llm = mock.Mock(id="dev.dock.llm", permissions=[], uses_servers=(), server=None)
    assert session.invoke_inputs(llm, "chat", {}) == {"exit_code": 1}
    warned = [e[2] for e in events if e[1] == "warn"]
    assert len(warned) == 1 and ("unreachable" if consented else "not been allowed") in warned[0]


@pytest.mark.parametrize(
    "change, exit_code, said",
    [("unroute", 0, None), ("unpair", 1, "not paired"), ("repair", 1, "dock mesh use echo amy")],
)
def test_a_forwarder_of_a_route_that_changed_is_stopped_before_the_next_run(lan, change, exit_code, said):  # noqa: F811
    # bug: the session keeps forwarding to a peer after unroute / forget / re-pair, and the local server sees a taken port
    store, fp = lan.b_store, lan.a.fingerprint
    port = free_port()
    Routes(store).set("echo", "amy", fp)
    Routes(store).allow("p", "amy", "echo", fp)
    events = []
    session = Session(
        store, lambda pid: RecordingUI(pid, events), approver=approve.Approver(False, False, lambda _q: None)
    )
    session._forward("p", "echo", port)
    assert exchange(port, b"x") == b"x"
    old = Peers(store).get("amy")
    if change == "unroute":
        Routes(store).unset("echo")
    else:
        Peers(store).remove("amy")
        if change == "repair":
            Peers(store).add(
                Peer(name="amy", fingerprint="other-fp", address=old.address, port=old.port, proto=1)
            )
    manifest = mock.Mock(id="p", permissions=[], uses_servers=("dev.dock.echo",), server=None)
    free_when_ensured = []
    with (
        mock.patch.object(Session, "start", return_value=FakeProc()),
        mock.patch.object(store, "get", return_value=mock.Mock(server=mock.Mock(port=port, local_only=False))),
        mock.patch.object(store, "server_granted", return_value=True),
        mock.patch.object(
            server, "ensure", side_effect=lambda *a, **k: free_when_ensured.append(_closed(port))
        ),
    ):
        assert session.invoke_inputs(manifest, "go", {}) == {"exit_code": exit_code}
    assert session.forwards == {} and _closed(port)
    if said is None:
        assert free_when_ensured[:1] == [True]  # the local server found its port free
    else:
        assert any(said in e[2] for e in events if e[1] == "warn")
    session.close()


def _closed(port):
    try:
        exchange(port, b"y", 1)
    except OSError:
        return True
    return False


def test_a_plugin_whose_name_ends_in_llm_is_not_routed_as_the_llm(store):
    # bug: dev.example.llm uses the llm route (the same name rule as `mesh serve` must apply)
    pair(store)
    Routes(store).set("llm", "mini", "fp-mini")
    session, _ = llm_session(store)
    manifest = mock.Mock(id="p", permissions=[], uses_servers=("dev.example.llm",), server=None)
    with (
        mock.patch.object(Session, "start", return_value=FakeProc()),
        mock.patch.object(store, "get", return_value=mock.Mock(server=mock.Mock(port=8123, local_only=False))),
        mock.patch.object(store, "server_granted", return_value=True),
        mock.patch.object(server, "ensure") as ensure,
        mock.patch.object(forward, "ensure_forward") as fwd,
    ):
        assert session.invoke_inputs(manifest, "go", {}) == {"exit_code": 0}
    fwd.assert_not_called()
    assert ensure.call_count == 2  # the dependency's own server, then the plugin's
