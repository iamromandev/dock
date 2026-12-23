"""The gateway over real TLS on loopback: A serves, B is paired with A, C is not."""

import asyncio
import socket
import ssl
import struct
import threading
import time

import pytest
from hostkit.mesh import gateway, tlsctx, wire
from hostkit.mesh.peers import Peer, Peers
from hostkit.mesh.wire import MeshError

SECRET = b"SECRET-BODY-0123456789"


class Live:
    """A Gateway on 127.0.0.1:<free port> in its own event loop thread."""

    def __init__(self, gw):
        self.gw, self.loop = gw, asyncio.new_event_loop()
        ready = threading.Event()

        def run():
            asyncio.set_event_loop(self.loop)
            self.loop.run_until_complete(gw.start())
            ready.set()
            self.loop.run_forever()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        assert ready.wait(5)

    def stop(self):
        if not self.thread.is_alive():
            return
        asyncio.run_coroutine_threadsafe(self.gw.close(), self.loop).result(5)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)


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
def world(make_machine):
    a_store, a = make_machine("a")
    b_store, b = make_machine("b")
    _, c = make_machine("c")
    Peers(a_store).add(
        Peer(
            name="bee",
            fingerprint=b.fingerprint,
            address="127.0.0.1",
            port=0,
            proto=1,
            cert_pem=b.cert_pem.decode(),
        )
    )
    echo = Echo()
    lines, opened = [], []
    lives = []

    def start(shared=None, **kw):
        kw.setdefault("bind", "127.0.0.1")
        gw = gateway.Gateway(
            a,
            Peers(a_store),
            shared if shared is not None else {"echo": echo.port},
            port=0,
            emit=lines.append,
            **kw,
        )
        lives.append(live := Live(gw))
        return live

    yield type(
        "W",
        (),
        {
            "a": a,
            "b": b,
            "c": c,
            "a_store": a_store,
            "start": staticmethod(start),
            "lines": lines,
            "echo": echo,
            "opened": opened,
        },
    )
    for live in lives:
        live.stop()
    echo.sock.close()


def connect(world, ident, live):
    sock = socket.create_connection(("127.0.0.1", live.gw.port), 5)
    try:
        tls, _ = tlsctx.client_handshake(tlsctx.client_ctx(ident), sock, world.a.fingerprint)
    except BaseException:
        sock.close()
        raise
    tls.settimeout(5)
    return tls


def ask(world, live, header, ident=None):
    with connect(world, ident or world.b, live) as tls:
        wire.write_header(tls, header)
        return wire.read_header(tls)


def test_probe_and_list_answer_a_paired_peer(world):
    # bug: probe not carrying the protocol number, or list showing servers that are not shared
    live = world.start({"image": 1, "llm": 2})
    assert ask(world, live, {"op": "probe"}) == {"ok": True, "proto": wire.MESH_PROTO}
    assert ask(world, live, {"op": "list"}) == {"ok": True, "servers": ["image", "llm"]}


def _is_closed(tls) -> bool:
    """True when the gateway ended the session (EOF or a TLS alert); False when it is still open (a read times out)."""
    tls.settimeout(4)
    try:
        return tls.recv(1) == b""
    except TimeoutError:
        return False
    except OSError:
        return True


def test_an_unpaired_cert_gets_no_answer(world):
    # bug: accepting any client cert, or a peer that was never paired reading the shared list
    live = world.start()
    with pytest.raises((MeshError, OSError)) as caught:
        ask(world, live, {"op": "list"}, ident=world.c)
    # the client sees the TLS alert as a reset, a broken pipe (Linux) or an SSL error, or the connection ending early;
    # never a timeout
    assert isinstance(caught.value, ConnectionResetError | BrokenPipeError | ssl.SSLError) or "ended early" in str(
        caught.value
    ), repr(caught.value)
    assert _wait_for(lambda: world.lines)
    assert "peer=-" in world.lines[0] and "closed: SSLCertVerificationError" in world.lines[0], world.lines


def test_a_peer_forgotten_while_the_gateway_runs_is_refused(world):
    # bug: trusting the cert loaded at start-up without checking the peers file again (the pin)
    live = world.start()
    assert ask(world, live, {"op": "probe"})["ok"] is True
    Peers(world.a_store).remove("bee")
    with pytest.raises((MeshError, OSError)):
        ask(world, live, {"op": "probe"})


def test_open_pipes_bytes_both_ways_and_the_log_line_holds_no_body(world):
    # bug: bytes piped one way only, a body written to the log, or a log line without peer, op, server and counts
    live = world.start()
    with connect(world, world.b, live) as tls:
        wire.write_header(tls, {"op": "open", "server": "echo"})
        assert wire.read_header(tls) == {"ok": True}
        tls.sendall(SECRET)
        got = b""
        while len(got) < len(SECRET):
            got += tls.recv(4096)
        assert got == SECRET
    deadline = time.monotonic() + 5
    while not world.lines and time.monotonic() < deadline:
        time.sleep(0.02)
    (line,) = world.lines
    assert "peer=bee" in line and "op=open" in line and "server=echo" in line
    assert f"in={len(SECRET)} out={len(SECRET)}" in line
    assert SECRET.decode() not in line


@pytest.mark.parametrize("name, error", [("nope", "not shared"), ("down", "not running")])
def test_open_of_a_server_that_is_not_shared_or_not_running_is_refused_and_closed(world, name, error):
    # bug: dialling a name the owner did not share, or hanging when the local server is down
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        dead = s.getsockname()[1]
    live = world.start({"echo": world.echo.port, "down": dead})
    with connect(world, world.b, live) as tls:
        wire.write_header(tls, {"op": "open", "server": name})
        assert wire.read_header(tls) == {"ok": False, "error": error}
        assert tls.recv(1) == b""


def test_open_starts_a_down_server_through_ensure_and_then_connects(world):
    # bug: ensure never called, or called but the connection not retried
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        later = s.getsockname()[1]
    calls = []

    def ensure(name):
        calls.append(name)
        echo = Echo.__new__(Echo)
        echo.sock = socket.socket()
        echo.sock.bind(("127.0.0.1", later))
        echo.sock.listen()
        threading.Thread(target=echo._serve, daemon=True).start()

    live = world.start({"late": later}, ensure=ensure)
    with connect(world, world.b, live) as tls:
        wire.write_header(tls, {"op": "open", "server": "late"})
        assert wire.read_header(tls) == {"ok": True}
        tls.sendall(b"hi")
        assert tls.recv(2) == b"hi"
    assert calls == ["late"]


@pytest.mark.parametrize(
    "host, private",
    [
        ("127.0.0.1", True),
        ("10.1.2.3", True),
        ("172.16.0.1", True),
        ("172.31.255.255", True),
        ("192.168.1.5", True),
        ("169.254.9.9", True),
        ("::1", True),
        ("fe80::1%en0", True),
        ("fd12:3456::1", True),
        ("::ffff:192.168.1.5", True),
        ("8.8.8.8", False),
        ("172.32.0.1", False),
        ("100.64.0.1", False),
        ("2001:4860::1", False),
        ("::ffff:8.8.8.8", False),
        ("not an address", False),
        ("", False),
    ],
)
def test_only_private_and_loopback_sources_are_allowed(host, private):
    # bug: a public address accepted, or a range (172.16/12 edge, ULA, mapped v4) mis-judged
    assert gateway.is_private_source(host) is private


def test_a_public_source_is_closed_at_once_without_a_handshake(world, monkeypatch):
    # bug: the source check run after (or without) the TLS handshake
    monkeypatch.setattr(gateway, "is_private_source", lambda _h: False)
    live = world.start()
    sock = socket.create_connection(("127.0.0.1", live.gw.port), 5)
    sock.settimeout(5)
    with sock:
        assert sock.recv(1) == b""
    deadline = time.monotonic() + 5
    while not world.lines and time.monotonic() < deadline:
        time.sleep(0.02)
    assert "source address is not private" in world.lines[0]


def _wait_for(predicate, seconds=5.0):
    deadline = time.monotonic() + seconds
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.02)
    return predicate()


@pytest.mark.parametrize(
    "raw, note",
    [
        (b"", "TimeoutError"),
        (struct.pack(">H", wire.MAX_HEADER + 1) + b"x" * 50, "outside 1.."),
        (
            struct.pack(">H", 4000) + b"[" * 4000,
            "header is not JSON",
        ),  # nested deep enough to overflow the JSON parser
    ],
)
def test_a_header_that_is_too_slow_too_big_or_too_deep_closes_the_connection(world, raw, note):
    # bug: waiting forever for the header, reading one over the limit, or a RecursionError escaping the handler
    live = world.start(header_seconds=0.3)
    with connect(world, world.b, live) as tls:
        if raw:
            tls.sendall(raw)
        tls.settimeout(3)
        assert tls.recv(1) == b""
    assert _wait_for(lambda: world.lines)
    assert note in world.lines[0]


def test_connections_over_the_cap_are_closed_and_the_slot_is_freed_afterwards(world):
    # bug: no cap (a flood of idle connections), or a closed connection never giving its slot back
    live = world.start(max_connections=1, header_seconds=30)
    held = connect(world, world.b, live)
    assert _wait_for(lambda: live.gw.active == 1)  # the gateway has counted it once its handshake is done
    with pytest.raises((MeshError, OSError)):  # the second session is refused once it is known to be a peer
        ask(world, live, {"op": "probe"})
    assert live.gw.active == 1
    held.close()
    assert _wait_for(lambda: live.gw.active == 0)
    assert ask(world, live, {"op": "probe"})["ok"] is True


def _open_echo(world, live):
    tls = connect(world, world.b, live)
    wire.write_header(tls, {"op": "open", "server": "echo"})
    assert wire.read_header(tls) == {"ok": True}
    return tls


def test_close_with_an_open_pipe_and_a_start_in_flight_returns_at_once(world):
    # bug: Gateway.close waiting for its clients (wait_closed) so that stop always ends in SIGKILL
    gate = threading.Event()
    live = world.start({"echo": world.echo.port, "slow": 1}, ensure=lambda _n: gate.wait(30))
    pipe = _open_echo(world, live)
    starting = connect(world, world.b, live)
    wire.write_header(starting, {"op": "open", "server": "slow"})  # blocks in ensure
    assert _wait_for(lambda: live.gw.active == 2)
    began = time.monotonic()
    live.stop()
    assert time.monotonic() - began < 3
    assert _is_closed(pipe)
    gate.set()
    pipe.close()
    starting.close()


def test_a_forgotten_peers_open_pipe_is_closed_and_an_idle_pipe_times_out(world):
    # bug: forget leaving open sessions alive for good (the pin is only checked at connect), or a pipe with no idle limit
    live = world.start(refresh_seconds=0.2, idle_seconds=1.5)
    forgotten = _open_echo(world, live)
    forgotten.sendall(b"ping")
    assert forgotten.recv(4) == b"ping"
    Peers(world.a_store).remove("bee")
    assert _is_closed(forgotten)
    assert live.gw.active == 0 or _wait_for(lambda: live.gw.active == 0)


def test_an_idle_pipe_times_out_but_a_busy_one_does_not(world):
    # bug: no idle timeout (a silent session holding a slot forever), or one that ignores traffic
    live = world.start(idle_seconds=0.6)
    busy, idle = _open_echo(world, live), _open_echo(world, live)
    for _ in range(4):
        time.sleep(0.3)
        busy.sendall(b"x")
        assert busy.recv(1) == b"x"
    assert _is_closed(idle)
    busy.sendall(b"y")
    assert busy.recv(1) == b"y"


def test_one_source_cannot_fill_the_pre_auth_slots_and_a_paired_peer_still_connects(world, monkeypatch):
    # bug: unauthenticated connections counted against the same budget as sessions, or no per-source limit
    # (every test client is 127.0.0.1, so the address the limit counts by is switched for the paired peer)
    source = ["flooder"]
    monkeypatch.setattr(gateway, "_source_key", lambda _host: source[0])
    live = world.start(max_unauth_per_ip=2, handshake_seconds=30)
    junk = [socket.create_connection(("127.0.0.1", live.gw.port), 5) for _ in range(3)]  # never speak
    try:
        junk[2].settimeout(3)
        assert junk[2].recv(1) == b""  # the third is closed at once
        junk[0].settimeout(0.3)
        with pytest.raises(TimeoutError):  # the first two are still waiting for a handshake
            junk[0].recv(1)
        source[0] = "peer"
        assert ask(world, live, {"op": "probe"})["ok"] is True  # a peer from another address is served
    finally:
        for sock in junk:
            sock.close()


def test_a_connection_that_never_handshakes_is_dropped_and_refusals_are_logged_once_per_source(world):
    # bug: a silent connection holding a slot for the whole handshake allowance, or one log line per refused connection
    live = world.start(max_unauth_per_ip=1, handshake_seconds=0.5)
    held = socket.create_connection(("127.0.0.1", live.gw.port), 5)
    held.settimeout(3)
    refused = []
    for _ in range(4):
        sock = socket.create_connection(("127.0.0.1", live.gw.port), 5)
        sock.settimeout(3)
        assert sock.recv(1) == b""
        refused.append(sock)
    assert [line for line in world.lines if "refused" in line] and len(
        [ln for ln in world.lines if "refused" in ln]
    ) == 1
    assert held.recv(1) == b""  # dropped after 0.5 s without a handshake
    for sock in refused:
        sock.close()
    held.close()


def _dead_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.parametrize("hangs", [False, True])
def test_a_start_that_fails_or_hangs_answers_not_running_and_is_not_retried_for_a_while(world, hangs):
    # bug: a hanging ensure holding the session for ever, or every open retrying a start that just failed
    calls, gate = [], threading.Event()

    def ensure(name):
        calls.append(name)
        if hangs:
            gate.wait(10)
        raise RuntimeError("cannot start")

    live = world.start({"down": _dead_port()}, ensure=ensure, ensure_seconds=0.3)
    for _ in range(2):
        began = time.monotonic()
        assert ask(world, live, {"op": "open", "server": "down"}) == {"ok": False, "error": "not running"}
        assert time.monotonic() - began < 3
    assert calls == ["down"]
    gate.set()


@pytest.mark.parametrize("port_now", ["moved", None])
def test_the_port_is_looked_up_again_when_a_session_opens(world, port_now):
    # bug: dialling the port that was read when the gateway started, after the plugin changed or lost its server
    live = world.start({"echo": _dead_port()}, resolve=lambda _n: world.echo.port if port_now else None)
    if port_now:
        with _open_echo(world, live) as tls:
            tls.sendall(b"hi")
            assert tls.recv(2) == b"hi"
    else:
        assert ask(world, live, {"op": "open", "server": "echo"}) == {"ok": False, "error": "not running"}
