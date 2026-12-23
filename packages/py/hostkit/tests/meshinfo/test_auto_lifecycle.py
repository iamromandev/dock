"""A Session with an automatic route: the peer is chosen when the run's forwarder starts and kept for the run."""

import socket
import threading
from unittest import mock

import pytest
from hostkit import approve, server
from hostkit.lifecycle import Session
from hostkit.mesh import forward, gateway
from hostkit.mesh.peers import Peer, Peers
from hostkit.mesh.routes import AutoRoutes, Routes
from hostkit.mesh.wire import MeshError
from hostkit.process import PluginError
from test_info_op import Live
from test_lifecycle_seams import RecordingUI

DEP = "dev.dock.news"


def pair(store, name="gpubox", fp="fp-gpubox"):
    Peers(store).add(Peer(name=name, fingerprint=fp, address="127.0.0.1", port=1, proto=1))
    return Peers(store).get(name)


class FakeProc:
    handlers: dict = {}

    def __init__(self, during=None):
        self.during = during

    def alive(self):
        return True

    def send_request(self, method, params):
        return 1

    def wait_for(self, invoke_id, method, timeout=None):
        if self.during:
            self.during()
        return {"exit_code": 0}


def session_for(store, interactive=False):
    events = []
    approver = approve.Approver(False, interactive, lambda _q: "y")
    return Session(store, lambda pid: RecordingUI(pid, events), approver=approver), events


def test_an_auto_routed_server_is_chosen_per_run_forwarded_to_that_peer_and_never_started_here(store):
    # bug: an auto route starts the local server, or forwards to a peer other than the chosen one
    peer = pair(store)
    AutoRoutes(store).set("news")
    session, events = session_for(store)
    manifest = mock.Mock(id="p", permissions=[], uses_servers=(DEP,), server=None)
    fwd = mock.Mock(alive=True, peer=peer)
    with (
        mock.patch.object(Session, "start", return_value=FakeProc()),
        mock.patch.object(store, "get", return_value=mock.Mock(server=mock.Mock(port=8123, local_only=False))),
        mock.patch.object(store, "server_granted", return_value=True),
        mock.patch.object(server, "ensure") as ensure,
        mock.patch.object(
            forward, "choose", return_value=(peer, "news: on gpubox (auto: cuda, idle)")
        ) as choose,
        mock.patch.object(forward, "ensure_forward", return_value=fwd) as ensure_fwd,
        mock.patch.object(store, "notice") as notice,
    ):
        assert session.invoke_inputs(manifest, "go", {}) == {"exit_code": 0}
    assert choose.call_args.args[1:3] == ("p", "news")
    assert (
        ensure_fwd.call_args.args[1:4] == ("p", "news", 8123) and ensure_fwd.call_args.kwargs["peer"] is peer
    )
    notice.assert_any_call("news: on gpubox (auto: cuda, idle)")
    assert [c.args[1] for c in ensure.call_args_list] == [manifest]  # only the plugin's own server
    fwd.stop.assert_called_once()
    assert session.forwards == {}


def test_an_auto_llm_is_chosen_once_and_every_chat_is_checked_against_that_peer(store):
    # bug: each chat (or the llm container) picks its own peer, or a plugin allowed elsewhere chats on the chosen one
    peer = pair(store)
    AutoRoutes(store).set("llm")
    Routes(store).allow("dev.dock.a", "gpubox", "llm", "fp-gpubox")
    session, _ = session_for(store)
    a = mock.Mock(id="dev.dock.a", permissions=["llm"], uses_servers=(), server=None)
    fwd = mock.Mock(alive=True, peer=peer)
    chats = []

    def during():
        handler = session._handlers(FakeProc(), a, RecordingUI("a", []))["llm.chat"]
        chats.extend(handler({"text": str(i)}) for i in range(3))
        # the llm container's own start finds the forwarder and reuses it
        session._forward(None, "llm", forward.LLM_FORWARD_PORT)
        # a plugin that was not allowed on the chosen peer is refused
        b = mock.Mock(id="dev.dock.b", permissions=["llm"])
        with pytest.raises(PluginError, match="has not been allowed"):
            session._handlers(FakeProc(), b, RecordingUI("b", []))["llm.chat"]({"text": "x"})

    with (
        mock.patch.object(Session, "start", return_value=FakeProc(during)),
        mock.patch.object(session, "_llm") as broker,
        mock.patch.object(
            forward, "choose", return_value=(peer, "llm: on gpubox (auto: cuda, idle)")
        ) as choose,
        mock.patch.object(forward, "ensure_forward", return_value=fwd) as ensure_fwd,
    ):
        assert session.invoke_inputs(a, "go", {}) == {"exit_code": 0}
    assert choose.call_count == 1 and choose.call_args.args[1:3] == ("dev.dock.a", "llm")
    assert broker.return_value.submit.call_count == 3 and len(chats) == 3
    assert all(c.kwargs["peer"] is peer for c in ensure_fwd.call_args_list)


def test_a_forwarder_of_an_auto_route_is_kept_while_the_route_and_peer_stay_and_stopped_when_they_change(
    store,
):
    # bug: a run drops its forwarder at the next check (a second chosen peer), or keeps one for a removed route
    peer = pair(store)
    AutoRoutes(store).set("news")
    session, _ = session_for(store)
    fwd = mock.Mock(peer=peer)
    session.forwards["news"] = fwd
    session._prune_forwards()
    assert session.forwards == {"news": fwd}
    Peers(store).remove("gpubox")
    pair(store, fp="other-fp")  # the same name, another machine
    session._prune_forwards()
    assert session.forwards == {}
    fwd.stop.assert_called_once()
    session.forwards["news"] = mock.Mock(peer=Peers(store).get("gpubox"))
    AutoRoutes(store).unset("news")
    session._prune_forwards()
    assert session.forwards == {}


def test_an_auto_route_with_no_usable_peer_stops_the_run_with_the_reason(store):
    # bug: the MeshError of choosing escapes as a traceback, or the plugin runs against a local copy
    pair(store)
    AutoRoutes(store).set("news")
    session, events = session_for(store)
    manifest = mock.Mock(id="p", permissions=[], uses_servers=(DEP,), server=None)
    with (
        mock.patch.object(Session, "start", return_value=FakeProc()),
        mock.patch.object(store, "get", return_value=mock.Mock(server=mock.Mock(port=8123, local_only=False))),
        mock.patch.object(server, "ensure") as ensure,
        mock.patch.object(forward, "choose", side_effect=MeshError("no paired machine can run news now")),
    ):
        assert session.invoke_inputs(manifest, "go", {}) == {"exit_code": 1}
    assert ("p", "warn", "no paired machine can run news now") in events
    ensure.assert_not_called()


# real gateways on loopback: the real choose, ensure_forward and Forwarder ---------------------------------------


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Echo:
    """A local server that sends back every byte it gets."""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._echo, args=(conn,), daemon=True).start()

    @staticmethod
    def _echo(conn):
        with conn:
            while data := conn.recv(4096):
                conn.sendall(data)


@pytest.fixture
def mesh(make_machine):
    """Machine `me` (the Session's) paired with `amy` and `cat`: each a real gateway sharing news and llm."""
    me_store, me = make_machine("me")
    echo = Echo()
    lives, machines = [], {}
    for name in ("amy", "cat"):
        store, ident_ = make_machine(name)
        Peers(store).add(Peer("me", me.fingerprint, "127.0.0.1", 0, 1, cert_pem=me.cert_pem.decode()))
        gw = gateway.Gateway(
            ident_,
            Peers(store),
            {"news": echo.port, "llm": echo.port},
            port=0,
            bind="127.0.0.1",
            emit=lambda _l: None,
        )
        lives.append(Live(gw))
        machines[name] = (ident_, gw)

    def pair_with(name):
        ident_, gw = machines[name]
        Peers(me_store).add(
            Peer(name, ident_.fingerprint, "127.0.0.1", gw.port, 1, cert_pem=ident_.cert_pem.decode())
        )

    yield type("M", (), {"store": me_store, "machines": machines, "pair_with": staticmethod(pair_with)})
    for live in lives:
        live.stop()
    echo.sock.close()


def echoes(port: int) -> bool:
    with socket.create_connection(("127.0.0.1", port), 5) as s:
        s.sendall(b"hi")
        return s.recv(2) == b"hi"


def test_a_second_plugin_reuses_the_running_forwarder_with_its_own_consent_and_a_repaired_peer_ends_it(mesh):
    # bug: a plugin never allowed on the chosen peer rides the forwarder, or a forwarder outlives a re-pair
    store = mesh.store
    mesh.pair_with("amy")
    amy_fp = mesh.machines["amy"][0].fingerprint
    AutoRoutes(store).set("news")
    Routes(store).allow("p1", "amy", "news", amy_fp)
    session, _ = session_for(store)
    port = free_port()
    try:
        session._forward("p1", "news", port)
        first = session.forwards["news"]
        assert first.peer.name == "amy" and first.alive and echoes(port)
        with pytest.raises(MeshError, match="has not been allowed"):
            session._forward("p2", "news", port)
        assert session.forwards["news"] is first
        Routes(store).allow("p2", "amy", "news", amy_fp)
        session._forward("p2", "news", port)
        assert session.forwards["news"] is first
        # amy is paired again, now as the other machine: the forwarder must go, and the next run chooses again
        Peers(store).remove("amy")
        cat, gw = mesh.machines["cat"]
        Peers(store).add(
            Peer("amy", cat.fingerprint, "127.0.0.1", gw.port, 1, cert_pem=cat.cert_pem.decode())
        )
        session._prune_forwards()
        assert session.forwards == {} and not first.alive
        Routes(store).allow("p1", "amy", "news", cat.fingerprint)
        session._forward("p1", "news", port)
        second = session.forwards["news"]
        assert second is not first and second.peer.fingerprint == cat.fingerprint and echoes(port)
    finally:
        session._stop_forwards()


@pytest.mark.parametrize("how", ["forget", "repair"])
def test_a_chat_is_refused_once_the_chosen_peer_is_forgotten_or_paired_again_in_the_session(mesh, how):
    # bug: chats keep going through the old forwarder because the plugin's old consent still matches its peer
    store = mesh.store
    mesh.pair_with("amy")
    amy_fp = mesh.machines["amy"][0].fingerprint
    AutoRoutes(store).set("llm")
    Routes(store).allow("p1", "amy", "llm", amy_fp)
    session, _ = session_for(store)
    manifest = mock.Mock(id="p1", permissions=["llm"])
    try:
        with mock.patch.object(session, "_llm") as broker:
            session._forward("p1", "llm", free_port())
            session._chat(mock.Mock(), manifest, {"text": "x"})
            assert broker.return_value.submit.call_count == 1
            if how == "forget":
                Routes(store).forget_peer("amy")
                Peers(store).remove("amy")
            else:
                Peers(store).remove("amy")
                cat, gw = mesh.machines["cat"]
                Peers(store).add(
                    Peer("amy", cat.fingerprint, "127.0.0.1", gw.port, 1, cert_pem=cat.cert_pem.decode())
                )
            with pytest.raises(PluginError):
                session._chat(mock.Mock(), manifest, {"text": "y"})
            assert broker.return_value.submit.call_count == 1
    finally:
        session._stop_forwards()


def test_a_chosen_peer_that_fails_its_check_gives_way_to_the_next_allowed_one_never_to_this_machine(
    mesh, monkeypatch
):
    # bug: one peer going away between the choice and the check fails the run although another allowed peer is up
    store = mesh.store
    for name in ("amy", "cat"):
        mesh.pair_with(name)
        Routes(store).allow("p1", name, "news", mesh.machines[name][0].fingerprint)
    AutoRoutes(store).set("news")
    real, tried = forward._check_peer, []

    def check(me, peer, server):
        tried.append(peer.name)
        if len(tried) == 1:
            raise forward.PeerUnusable(f"{peer.name} is unreachable")
        real(me, peer, server)

    monkeypatch.setattr(forward, "_check_peer", check)
    session, _ = session_for(store)
    try:
        session._forward("p1", "news", free_port())
        assert len(tried) == 2 and tried[0] != tried[1]
        assert session.forwards["news"].peer.name == tried[1]
        tried.clear()
        monkeypatch.setattr(
            forward, "_check_peer", lambda *_a: (_ for _ in ()).throw(forward.PeerUnusable("down"))
        )
        with pytest.raises(MeshError, match="never falls back"):
            session._forward("p1", "news", free_port())
    finally:
        session._stop_forwards()
