"""The forwarder and ensure_forward: a local port that carries connections to a paired machine's shared server.

Machine `a` shares an echo server through a real gateway on loopback; machine `b` is the one that runs the job."""

import asyncio
import os
import socket
import subprocess
import sys
import threading

import pytest
import dockenv
from hostkit import approve, isolation
from hostkit.mesh import forward, gateway, identity
from hostkit.mesh.peers import Peer, Peers
from hostkit.mesh.routes import Routes
from hostkit.mesh.wire import MeshError
from test_gateway import Echo, Live

PLUGIN = "dev.dock.echo"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def exchange(port: int, data: bytes, timeout: float = 5.0) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout) as s:
        s.sendall(data)
        got = b""
        while len(got) < len(data):
            chunk = s.recv(65536)
            if not chunk:
                break
            got += chunk
        return got


class Notes:
    def __init__(self):
        self.lines = []

    def __call__(self, text):
        self.lines.append(text)


@pytest.fixture
def lan(make_machine):
    a_store, a = make_machine("a")
    b_store, b = make_machine("b")
    echo = Echo()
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
    live = Live(
        gateway.Gateway(
            a, Peers(a_store), {"echo": echo.port}, port=0, bind="127.0.0.1", emit=lambda _l: None
        )
    )
    Peers(b_store).add(
        Peer(
            name="amy",
            fingerprint=a.fingerprint,
            address="127.0.0.1",
            port=live.gw.port,
            proto=1,
            cert_pem=a.cert_pem.decode(),
        )
    )
    forwarders = []

    def ensure(server="echo", port=None, ask=None, interactive=True, plugin=PLUGIN, notes=None, allowed=True):
        Routes(b_store).set(server, "amy", a.fingerprint)
        if allowed:
            Routes(b_store).allow(plugin, "amy", server, a.fingerprint)
        fwd = forward.ensure_forward(
            b_store,
            plugin,
            server,
            port or free_port(),
            notes or Notes(),
            lambda: False,
            approve.Approver(False, interactive, ask or (lambda _q: None)),
        )
        forwarders.append(fwd)
        return fwd

    yield type(
        "L",
        (),
        {
            "a": a,
            "b": b,
            "b_store": b_store,
            "live": live,
            "echo": echo,
            "ensure": staticmethod(ensure),
            "a_store": a_store,
        },
    )
    for fwd in forwarders:
        fwd.stop()
    live.stop()
    echo.sock.close()


def test_a_local_port_carries_bytes_to_the_peers_server_until_it_stops(lan):
    # bug: the forwarder does not pin/auth to the gateway, drops bytes, serves one connection only, or outlives stop()
    fwd = lan.ensure()
    payload = os.urandom(300_000)
    results = {}
    threads = [
        threading.Thread(target=lambda i=i: results.__setitem__(i, exchange(fwd.port, payload + bytes([i]))))
        for i in range(3)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert all(results[i] == payload + bytes([i]) for i in range(3))
    assert fwd.alive
    fwd.stop()
    assert not fwd.alive
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", fwd.port), 1)


def test_a_forwarder_that_cannot_start_says_why_and_a_port_in_use_is_not_taken_over(lan, monkeypatch):
    # bug: dock binds beside (or over) a local copy of the server, or a start that is only slow is reported as a busy port
    local = Echo()
    with pytest.raises(
        MeshError, match=rf"port {local.port} is in use \(a local server or another dock run\)"
    ):
        lan.ensure(port=local.port)
    assert exchange(local.port, b"mine") == b"mine"
    local.sock.close()

    async def never(*args, **kwargs):
        await asyncio.sleep(30)

    monkeypatch.setattr(asyncio, "start_server", never)
    monkeypatch.setattr(forward, "START_SECONDS", 0.2)
    peer = Peers(lan.b_store).get("amy")
    fwd = forward.Forwarder(identity.load_or_create(lan.b_store), peer, "echo", free_port())
    with pytest.raises(MeshError, match="didn't start") as e:
        fwd.start()
    assert "in use" not in str(e.value) and not fwd.alive


def test_an_unreachable_peer_names_the_peer_and_server_and_starts_nothing(lan):
    # bug: a down peer falls back to local silently, or the error does not say which peer and server
    lan.live.stop()
    port = free_port()
    with pytest.raises(MeshError) as e:
        lan.ensure(port=port)
    assert "amy" in str(e.value) and "echo" in str(e.value) and "unreachable" in str(e.value)
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), 1)


def test_a_peer_that_does_not_share_the_server_is_an_error(lan):
    # bug: the run starts and the plugin fails later with a bare connection reset
    with pytest.raises(MeshError, match="amy isn't sharing image"):
        lan.ensure(server="image")


@pytest.mark.parametrize(
    "interactive, answer, ok", [(False, None, False), (True, "n", False), (True, "yes", True)]
)
def test_the_first_use_of_a_peer_by_a_plugin_needs_consent_which_is_kept(lan, interactive, answer, ok):
    # bug: a plugin uses a remote machine unasked, a non-interactive run hangs or guesses, or the yes is asked again
    asked = []

    def ask(question):
        asked.append(question)
        return answer

    if not ok:
        with pytest.raises(MeshError) as e:
            lan.ensure(ask=ask, interactive=interactive, allowed=False)
        assert PLUGIN in str(e.value) and "amy" in str(e.value)
        assert ("one-shot" in str(e.value)) == (not interactive)
        assert not Routes(lan.b_store).consented(PLUGIN, "amy", "echo", lan.a.fingerprint)
        return
    fwd = lan.ensure(ask=ask, interactive=interactive, allowed=False)
    assert len(asked) == 1 and PLUGIN in asked[0] and "echo" in asked[0] and "amy" in asked[0]
    assert Routes(lan.b_store).consented(PLUGIN, "amy", "echo", lan.a.fingerprint)
    fwd.stop()
    lan.ensure(ask=ask, allowed=False)
    assert len(asked) == 1


@pytest.mark.skipif(
    sys.platform == "linux", reason="plain Docker on Linux has no host.docker.internal (see the README's DOCK_LLM_URL)"
)
def test_a_container_reaches_the_forwarder_through_host_docker_internal(lan):
    # bug: the forwarder is unreachable from a container (wrong bind), so every routed plugin fails
    rt = dockenv.runtime()
    if rt is None or not dockenv._reaches_daemon(rt):
        pytest.skip("no container runtime")
    image = "python:3.15.2-slim"
    if subprocess.run([rt, "image", "inspect", image], capture_output=True, check=False).returncode != 0:
        pytest.skip(f"{image} is not pulled")
    fwd = lan.ensure()
    code = (
        "import socket;s=socket.create_connection(('host.docker.internal',%d),10);s.sendall(b'ping');"
        "print(s.recv(16).decode())" % fwd.port
    )
    done = subprocess.run(
        [rt, "run", "--rm", image, "python", "-c", code],
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    assert done.stdout.strip() == "ping", done.stderr


def test_extra_env_is_added_to_the_container_env_and_wins_over_a_passthrough_value(monkeypatch):
    # bug: a routed llm still sees the host's DOCK_LLM_URL (passthrough comes after the by-value env)
    m = type("M", (), {"id": "dev.dock.llm", "env": ["DOCK_LLM_URL", "DOCK_LLM_MODEL"]})
    env = isolation.container_env(m, {"DOCK_LLM_URL": forward.LLM_URL})
    assert (
        env["DOCK_LLM_URL"] == "http://host.docker.internal:11534" and env["DOCK_PLUGIN_ID"] == "dev.dock.llm"
    )
    monkeypatch.setenv("DOCK_LLM_URL", "http://elsewhere:1")
    monkeypatch.setenv("DOCK_LLM_MODEL", "m")
    assert isolation.passthrough_env(m, {"DOCK_LLM_URL": "x"}) == ["DOCK_LLM_MODEL"]
    assert isolation.container_env(m).get("DOCK_LLM_URL") is None


def test_a_peer_paired_again_under_the_same_name_is_not_the_one_that_was_allowed(lan):
    # bug: consent and route are keyed by the peer's name, so a re-paired machine inherits the old yes
    lan.ensure().stop()  # allowed, routed, and used once
    peers = Peers(lan.b_store)
    old = peers.get("amy")
    peers.remove("amy")
    peers.add(
        Peer(
            name="amy",
            fingerprint="SHA256:another",
            address=old.address,
            port=old.port,
            proto=1,
            cert_pem=old.cert_pem,
        )
    )
    with pytest.raises(MeshError, match="dock mesh use echo amy"):  # the route was set for the old machine
        forward.ensure_forward(
            lan.b_store,
            PLUGIN,
            "echo",
            free_port(),
            Notes(),
            lambda: False,
            approve.Approver(False, True, lambda _q: "y"),
        )
    Routes(lan.b_store).set("echo", "amy", "SHA256:another")
    asked = []
    with pytest.raises(MeshError, match="is not allowed"):
        forward.ensure_forward(
            lan.b_store,
            PLUGIN,
            "echo",
            free_port(),
            Notes(),
            lambda: False,
            approve.Approver(False, True, lambda q: asked.append(q) or "n"),
        )
    assert len(asked) == 1  # asked again, not served from the old consent


@pytest.mark.parametrize(
    "yes, interactive, answer, decision",
    [
        (True, False, "y", "refused"),
        (True, True, "n", "no"),
        (True, True, "y", "yes"),
        (False, True, None, "no"),
    ],
)
def test_route_consent_needs_a_terminal_and_a_typed_yes_and_warns_about_the_local_port(
    yes, interactive, answer, decision
):
    # bug: --yes answers for the user, or the prompt hides that local processes can reach the peer's server
    asked = []
    approver = approve.Approver(yes, interactive, lambda q: asked.append(q) or answer)
    assert approver.route("dev.dock.a", "echo", "amy") == decision
    assert len(asked) == (1 if interactive else 0)
    for text in asked:
        assert (
            "dev.dock.a" in text
            and "echo" in text
            and "amy" in text
            and "local processes and containers" in text
        )
