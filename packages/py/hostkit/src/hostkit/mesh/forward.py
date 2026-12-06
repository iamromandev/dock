"""The client side of a route: a local port that carries connections to a paired machine's shared server.

A plugin (in its container) talks to the port it always talks to, 127.0.0.1:<the server's port> on the host, reached
as host.docker.internal. The Forwarder listens there; for each connection it opens a pinned TLS connection to the
peer's gateway, sends {"op": "open", "server": name}, checks the reply and pipes bytes both ways (see gateway.py).

`ensure_forward` is to a route what server.ensure is to a local server: it checks the plugin may use the server on that
peer (asks once, keeps the answer), that the peer is up and shares the server, and starts the Forwarder. It never falls
back to a local server: a route that cannot be used is an error naming the peer and the server. The Session runs a
Forwarder only around the run that needs it (the port is open to every local process meanwhile).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import socket
import ssl
import threading
from collections.abc import Callable

from hostkit import uimsg
from hostkit.mesh import identity as ident
from hostkit.mesh import tlsctx, wire
from hostkit.mesh.gateway import IDLE_SECONDS, _close, _pipe, _read_header, _write_header
from hostkit.mesh.peers import Peer, Peers
from hostkit.mesh.routes import Routes
from hostkit.mesh.wire import MeshError

LLM_FORWARD_PORT = 11534  # not Ollama's own 11434: a local Ollama can run beside a routed llm
LLM_URL = f"http://host.docker.internal:{LLM_FORWARD_PORT}"
CONNECT_SECONDS = 3.0  # to reach the peer and finish the handshake
HEADER_SECONDS = 5.0  # for the peer's answer to "open"
PROBE_SECONDS = 3.0
START_SECONDS = 5.0


def _in_use(port: int) -> bool:
    """Whether something already listens on 127.0.0.1:<port>. Asked by connecting, because a bind would succeed beside a
    listener on the wildcard address on some systems and the two would share the traffic."""
    try:
        with socket.create_connection(("127.0.0.1", port), 0.5):
            return True
    except OSError:
        return False


class Forwarder:
    """Listens on 127.0.0.1:<port> in a thread of its own until stop(). `idle`: seconds without a byte that end a pipe."""

    def __init__(self, identity: ident.Identity, peer: Peer, server: str, port: int, idle: float = IDLE_SECONDS):
        self.peer, self.server, self.port, self.idle = peer, server, port, idle
        self._ctx = tlsctx.client_ctx(identity)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._tasks: set[asyncio.Task] = set()

    @property
    def alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        """Bind and serve; MeshError when the port is taken (by anything: it is never shared or stolen)."""
        shown = uimsg.sanitize(self.peer.name)
        busy = (f"port {self.port} is in use (a local server or another dock run), so the {self.server} server of {shown} "
                f"cannot be forwarded to it: stop the local {self.server} server, or run: dock mesh use {self.server} --local")
        if _in_use(self.port):
            raise MeshError(busy)
        loop = asyncio.new_event_loop()
        ready: concurrent.futures.Future = concurrent.futures.Future()

        def run() -> None:
            asyncio.set_event_loop(loop)
            try:
                srv = loop.run_until_complete(
                    asyncio.start_server(self._handle, "127.0.0.1", self.port, reuse_address=False))
            except BaseException as e:
                ready.set_exception(e)
                loop.close()
                return
            ready.set_result(None)
            try:
                loop.run_forever()
            finally:
                srv.close()
                for task in list(self._tasks):
                    task.cancel()
                loop.run_until_complete(asyncio.gather(*self._tasks, return_exceptions=True))
                with contextlib.suppress(Exception):
                    loop.run_until_complete(srv.wait_closed())
                loop.close()

        self._loop = loop
        self._thread = threading.Thread(target=run, daemon=True, name=f"mesh-forward-{self.server}")
        self._thread.start()
        try:
            ready.result(START_SECONDS)
        except TimeoutError as e:  # before OSError, which it is a kind of: slow is not busy
            self.stop()
            raise MeshError(f"the forwarder for the {self.server} server of {shown} didn't start within "
                            f"{START_SECONDS:g} seconds") from e
        except OSError as e:
            raise MeshError(busy) from e

    def stop(self) -> None:
        loop, thread = self._loop, self._thread
        if loop is not None and thread is not None and thread.is_alive():
            loop.call_soon_threadsafe(loop.stop)
            thread.join(5.0)

    async def _handle(self, creader: asyncio.StreamReader, cwriter: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._tasks.add(task)
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self.peer.address, self.peer.port, ssl=self._ctx, server_hostname=tlsctx.SNI,
                                        ssl_handshake_timeout=CONNECT_SECONDS), CONNECT_SECONDS)
            try:
                tlsctx.verify_pinned(writer.get_extra_info("ssl_object"), self.peer.fingerprint)
                await _write_header(writer, {"op": "open", "server": self.server})
                reply = await asyncio.wait_for(_read_header(reader), HEADER_SECONDS)
                if reply.get("ok") is True:
                    await _pipe(reader, writer, creader, cwriter, self.idle)
            finally:
                await _close(writer)
        except (OSError, MeshError, TimeoutError, asyncio.IncompleteReadError, ssl.SSLError):
            pass  # the plugin's connection is closed below: it sees a reset, as from a server that went away
        finally:
            self._tasks.discard(task)
            await _close(cwriter)


def _ask(me: ident.Identity, p: Peer, request: dict) -> dict:
    """One op against the peer's gateway (one connection per op); MeshError or OSError when it cannot be done."""
    with socket.create_connection((p.address, p.port), PROBE_SECONDS) as sock:
        sock.settimeout(PROBE_SECONDS)
        tls, _ = tlsctx.client_handshake(tlsctx.client_ctx(me), sock, p.fingerprint)
        with tls:
            wire.write_header(tls, request)
            return wire.read_header(tls)


def _check_peer(me: ident.Identity, peer: Peer, server: str) -> None:
    """MeshError unless the peer answers the probe op and lists `server` among what it shares."""
    name = uimsg.sanitize(peer.name)
    try:
        up = _ask(me, peer, {"op": "probe"}).get("ok") is True
        shared = _ask(me, peer, {"op": "list"}).get("servers") if up else None
    except (MeshError, OSError):
        up, shared = False, None
    if not up or not isinstance(shared, list):
        raise MeshError(f"{name} is unreachable, so the {server} server cannot run there (no local fallback: start "
                        f"'dock mesh serve {server}' on {name}, or run: dock mesh use {server} --local)")
    if server not in shared:
        raise MeshError(f"{name} isn't sharing {server}: run 'dock mesh serve {server}' on {name}, "
                        f"or run: dock mesh use {server} --local")


def route_peer(store, server: str) -> Peer:
    """The paired peer `server` is routed to. MeshError when there is no route, the peer is not paired any more, or the
    peer paired under that name now is not the machine the route was set for."""
    routes = Routes(store)
    peer_name = routes.get(server)
    if peer_name is None:
        raise MeshError(f"{server} has no route: dock mesh use {server} <peer>")
    peer = Peers(store).get(peer_name)
    shown = uimsg.sanitize(peer_name)
    if peer is None:
        raise MeshError(f"{server} is routed to {shown}, which is not paired: dock mesh use {server} --local")
    if routes.fingerprint(server) != peer.fingerprint:
        raise MeshError(f"{server} was routed to another machine than the {shown} paired now: "
                        f"run dock mesh use {server} {shown} to route it to this one")
    return peer


def consent(store, plugin_id: str, server: str, approver=None) -> Peer:
    """The peer of `server`'s route, once `plugin_id` may use that server there: asks (approver.route) when it has not
    been allowed yet and keeps a yes; without an `approver` it only checks. MeshError when it may not."""
    peer = route_peer(store, server)
    shown = uimsg.sanitize(peer.name)
    routes = Routes(store)
    if routes.consented(plugin_id, peer.name, server, peer.fingerprint):
        return peer
    decision = approver.route(plugin_id, server, shown) if approver is not None else "refused"
    if decision == "refused":
        raise MeshError(f"{plugin_id} has not been allowed to use the {server} server on {shown}: run it once as a "
                        "one-shot `dock <command>` to be asked (the answer is kept)")
    if decision != "yes":
        raise MeshError(f"{plugin_id} is not allowed to use the {server} server on {shown}")
    routes.allow(plugin_id, peer.name, server, peer.fingerprint)
    return peer


def ensure_forward(store, plugin_id: str | None, server: str, port: int, notice: Callable[[str], None],
                   cancelled: Callable[[], bool], approver, running: Forwarder | None = None) -> Forwarder:
    """Make sure `server` is reachable on 127.0.0.1:<port> through its route; returns the running Forwarder (`running`
    itself when it already serves this route). `approver` (approve.Approver) is asked once per (plugin, server, peer);
    `plugin_id` None: who may use it was settled already (the llm, per calling plugin).

    Raises MeshError (say it to the user) or KeyboardInterrupt (cancelled; nothing is left started).
    """
    peer = consent(store, plugin_id, server, approver) if plugin_id is not None else route_peer(store, server)
    shown = uimsg.sanitize(peer.name)
    if cancelled():
        raise KeyboardInterrupt
    _check_peer(ident.load_or_create(store), peer, server)
    if cancelled():
        raise KeyboardInterrupt
    if running is not None:
        if running.alive and (running.peer.fingerprint, running.port, running.server) == (peer.fingerprint, port, server):
            return running
        running.stop()
    forwarder = Forwarder(ident.load_or_create(store), peer, server, port)
    forwarder.start()
    notice(f"using the {server} server on {shown}")
    return forwarder
