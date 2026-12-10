"""The gateway's `info` op over real TLS on loopback: A serves, B is paired with A, C is not."""

import asyncio
import socket
import threading
import time

import pytest
from hostkit.mesh import gateway, hostinfo, tlsctx, wire
from hostkit.mesh.peers import Peer, Peers

DETAILS = {
    "gpu": {"kind": "cuda", "name": "RTX 4090", "memory_mb": 24576},
    "memory_total_mb": 65536,
    "available_mb": 51200,
    "cpus": 16,
    "os": "linux",
    "arch": "x86_64",
    "dock": "0.2.0",
}
NULLS = {
    "gpu": {"kind": None, "name": None, "memory_mb": None},
    "memory_mb": {"total": None, "available": None},
    "cpus": None,
    "os": None,
    "arch": None,
    "dock": None,
}


class Live:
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
        asyncio.run_coroutine_threadsafe(self.gw.close(), self.loop).result(5)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)


@pytest.fixture
def world(make_machine):
    a_store, a = make_machine("a")
    _, b = make_machine("b")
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
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    held = []

    def accept():
        while True:
            try:
                held.append(listener.accept()[0])
            except OSError:
                return

    threading.Thread(target=accept, daemon=True).start()
    lives = []

    def start(shared=None, **kw):
        kw.setdefault("details", lambda: DETAILS)
        gw = gateway.Gateway(
            a,
            Peers(a_store),
            shared if shared is not None else {"echo": listener.getsockname()[1]},
            port=0,
            bind="127.0.0.1",
            emit=lambda _l: None,
            **kw,
        )
        lives.append(live := Live(gw))
        return live

    yield type(
        "W", (), {"a": a, "b": b, "c": c, "start": staticmethod(start), "port": listener.getsockname()[1]}
    )
    for live in lives:
        live.stop()
    listener.close()


def connect(world, ident, live):
    sock = socket.create_connection(("127.0.0.1", live.gw.port), 5)
    tls, _ = tlsctx.client_handshake(tlsctx.client_ctx(ident), sock, world.a.fingerprint)
    tls.settimeout(5)
    return tls


def ask(world, live, header, ident=None):
    with connect(world, ident or world.b, live) as tls:
        wire.write_header(tls, header)
        return wire.read_header(tls)


def test_info_gives_the_schema_to_a_paired_peer_and_nothing_to_an_unpaired_one(world):
    # bug: a field renamed or missing, a stopped server shown running, or info served before the pin check
    dead = socket.socket()
    dead.bind(("127.0.0.1", 0))
    dead_port = dead.getsockname()[1]
    dead.close()
    live = world.start({"echo": world.port, "off": dead_port})
    assert ask(world, live, {"op": "info"}) == {
        "ok": True,
        "proto": wire.MESH_PROTO,
        "gpu": DETAILS["gpu"],
        "memory_mb": {"total": 65536, "available": 51200},
        "cpus": 16,
        "os": "linux",
        "arch": "x86_64",
        "dock": "0.2.0",
        "servers": {"echo": {"running": True, "sessions": 0}, "off": {"running": False, "sessions": 0}},
    }
    with pytest.raises(Exception):  # noqa: B017  the pinned handshake fails before any reply
        ask(world, live, {"op": "info"}, ident=world.c)


def test_sessions_count_while_open_and_return_to_zero_also_when_the_local_server_refuses(world):
    # bug: counter never decremented (leak on failure), or not counted while the session is open
    dead = socket.socket()
    dead.bind(("127.0.0.1", 0))
    dead_port = dead.getsockname()[1]
    dead.close()
    live = world.start()
    live.gw.shared["off"] = dead_port
    with connect(world, world.b, live) as tls:
        wire.write_header(tls, {"op": "open", "server": "echo"})
        assert wire.read_header(tls) == {"ok": True}
        assert ask(world, live, {"op": "info"})["servers"]["echo"]["sessions"] == 1
    assert ask(world, live, {"op": "open", "server": "off"}) == {"ok": False, "error": "not running"}
    for _ in range(50):
        servers = ask(world, live, {"op": "info"})["servers"]
        if servers["echo"]["sessions"] == 0:
            break
        time.sleep(0.1)
    assert servers["echo"]["sessions"] == 0 and servers["off"]["sessions"] == 0 and not live.gw.sessions


def test_sixty_four_long_named_servers_fit_the_header_and_say_truncated(world):
    # bug: reply over MAX_HEADER (the peer cannot read it), or truncation not flagged
    live = world.start({f"{i:02d}-" + "x" * 60: world.port for i in range(64)})
    reply = ask(world, live, {"op": "info"})
    assert reply["ok"] is True and reply["truncated"] is True and 0 < len(reply["servers"]) < 64
    assert len(gateway.json.dumps(reply, separators=(",", ":"))) <= wire.MAX_HEADER


def _boom():
    raise RuntimeError("detector broke")


def _hang():
    time.sleep(10)


@pytest.mark.parametrize("details", [_boom, _hang])
def test_a_failing_or_hanging_detector_gives_nulls_and_the_reply_still_arrives(world, details):
    # bug: info failing, or blocking the peer, because one detector did
    live = world.start(details=details, details_seconds=0.3)
    started = time.monotonic()
    reply = ask(world, live, {"op": "info"})
    assert (
        {k: reply[k] for k in NULLS} == NULLS
        and reply["ok"] is True
        and reply["servers"]["echo"]["running"] is True
    )
    assert time.monotonic() - started < 2


def test_one_slow_detector_nulls_only_its_own_fields(world, tmp_path, monkeypatch):
    # bug: one hung tool (nvidia-smi) makes the whole details dict null
    tool = tmp_path / "nvidia-smi"
    tool.write_text("#!/bin/sh\nsleep 5\necho x, 1\n")
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.setattr(hostinfo, "TIMEOUT_SECONDS", 2.5)
    hostinfo.clear_cache()
    meminfo = "MemTotal: 2048 kB\nMemAvailable: 1024 kB\n"

    def details():
        kw = {"read": lambda _p: meminfo, "system": "Linux"}
        return {**hostinfo.facts(machine="x86_64", **kw), "available_mb": hostinfo.available_mb(**kw)}

    reply = ask(world, world.start(details=details), {"op": "info"})
    hostinfo.clear_cache()
    assert reply["gpu"] == NULLS["gpu"] and reply["memory_mb"] == {"total": 2, "available": 1}
    assert reply["os"] == "linux" and reply["arch"] == "x86_64" and reply["cpus"] > 0 and reply["dock"]


def test_server_names_that_collapse_to_one_are_skipped_and_flagged(world):
    # bug: two names equal after sanitizing silently overwrite each other
    live = world.start({"a\x1b": world.port, "a\x07": world.port})
    reply = ask(world, live, {"op": "info"})
    assert list(reply["servers"]) == ["a�"] and reply["truncated"] is True
