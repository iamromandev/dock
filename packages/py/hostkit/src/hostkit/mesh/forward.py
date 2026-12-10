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
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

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

    def __init__(
        self, identity: ident.Identity, peer: Peer, server: str, port: int, idle: float = IDLE_SECONDS
    ):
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
        busy = (
            f"port {self.port} is in use (a local server or another dock run), so the {self.server} server of {shown} "
            f"cannot be forwarded to it: stop the local {self.server} server, or run: dock mesh use {self.server} --local"
        )
        if _in_use(self.port):
            raise MeshError(busy)
        loop = asyncio.new_event_loop()
        ready: concurrent.futures.Future = concurrent.futures.Future()

        def run() -> None:
            asyncio.set_event_loop(loop)
            try:
                srv = loop.run_until_complete(
                    asyncio.start_server(self._handle, "127.0.0.1", self.port, reuse_address=False)
                )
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
            raise MeshError(
                f"the forwarder for the {self.server} server of {shown} didn't start within "
                f"{START_SECONDS:g} seconds"
            ) from e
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
                asyncio.open_connection(
                    self.peer.address,
                    self.peer.port,
                    ssl=self._ctx,
                    server_hostname=tlsctx.SNI,
                    ssl_handshake_timeout=CONNECT_SECONDS,
                ),
                CONNECT_SECONDS,
            )
            try:
                tlsctx.verify_pinned(writer.get_extra_info("ssl_object"), self.peer.fingerprint)
                await _write_header(writer, {"op": "open", "server": self.server})
                reply = await asyncio.wait_for(_read_header(reader), HEADER_SECONDS)
                if reply.get("ok") is True:
                    await _pipe(reader, writer, creader, cwriter, self.idle)
            finally:
                await _close(writer)
        except OSError, MeshError, TimeoutError, asyncio.IncompleteReadError, ssl.SSLError:
            pass  # the plugin's connection is closed below: it sees a reset, as from a server that went away
        finally:
            self._tasks.discard(task)
            await _close(cwriter)


class PeerUnusable(MeshError):
    """The peer is unreachable or does not share the server (an automatic route may try another one)."""


class _Timed:
    """A socket whose every send and read has to finish before one deadline, however slowly the peer drips bytes."""

    def __init__(self, sock, deadline: float):
        self.sock, self.deadline = sock, deadline

    def _left(self) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("the peer did not answer in time")
        return left

    def recv(self, n: int) -> bytes:
        self.sock.settimeout(self._left())
        return self.sock.recv(n)

    def sendall(self, data: bytes) -> None:
        self.sock.settimeout(self._left())
        self.sock.sendall(data)


def _ask(me: ident.Identity, p: Peer, request: dict, deadline: float | None = None) -> dict:
    """One op against the peer's gateway (one connection per op), all of it done by `deadline` (a time.monotonic()
    value; default PROBE_SECONDS from now); MeshError or OSError (TimeoutError too) when it cannot be done."""
    if deadline is None:
        deadline = time.monotonic() + PROBE_SECONDS
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("the peer did not answer in time")
    with socket.create_connection((p.address, p.port), min(left, PROBE_SECONDS)) as sock:
        sock.settimeout(max(deadline - time.monotonic(), 0.001))
        tls, _ = tlsctx.client_handshake(tlsctx.client_ctx(me), sock, p.fingerprint)
        with tls:
            timed = _Timed(tls, deadline)
            wire.write_header(timed, request)
            return wire.read_header(timed)


def _check_peer(me: ident.Identity, peer: Peer, server: str) -> None:
    """MeshError unless the peer answers the probe op and lists `server` among what it shares."""
    name = uimsg.sanitize(peer.name)
    try:
        up = _ask(me, peer, {"op": "probe"}).get("ok") is True
        shared = _ask(me, peer, {"op": "list"}).get("servers") if up else None
    except MeshError, OSError:
        up, shared = False, None
    if not up or not isinstance(shared, list):
        raise PeerUnusable(
            f"{name} is unreachable, so the {server} server cannot run there (no local fallback: start "
            f"'dock mesh serve {server}' on {name}, or run: dock mesh use {server} --local)"
        )
    if server not in shared:
        raise PeerUnusable(
            f"{name} isn't sharing {server}: run 'dock mesh serve {server}' on {name}, "
            f"or run: dock mesh use {server} --local"
        )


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
        raise MeshError(
            f"{server} was routed to another machine than the {shown} paired now: "
            f"run dock mesh use {server} {shown} to route it to this one"
        )
    return peer


@dataclass(frozen=True)
class Info:
    """What a peer reported about itself (None: it did not know)."""

    gpu_kind: str | None
    gpu_name: str | None
    gpu_mb: int | None
    mem_total: int | None
    mem_avail: int | None
    cpus: int | None
    os: str | None
    arch: str | None
    dock: str | None
    servers: dict[str, tuple[bool, int]]


@dataclass(frozen=True)
class Candidate:
    """A peer that is online and shares the server; `info` None: an older dock that does not answer `info`."""

    peer: Peer
    info: Info | None
    rtt: float


def _opt(value: object, kind: type) -> Any:
    return value if isinstance(value, kind) and not isinstance(value, bool) else None


def _parse_info(reply: dict) -> Info:
    gpu = reply["gpu"] if isinstance(reply.get("gpu"), dict) else {}
    mem = reply["memory_mb"] if isinstance(reply.get("memory_mb"), dict) else {}
    servers: dict[str, tuple[bool, int]] = {}
    for name, st in reply["servers"].items():
        if isinstance(name, str) and isinstance(st, dict):
            sessions = _opt(st.get("sessions"), int)
            servers[name] = (st.get("running") is True, sessions if sessions is not None else 0)
    return Info(
        gpu_kind=_opt(gpu.get("kind"), str),
        gpu_name=_opt(gpu.get("name"), str),
        gpu_mb=_opt(gpu.get("memory_mb"), int),
        mem_total=_opt(mem.get("total"), int),
        mem_avail=_opt(mem.get("available"), int),
        cpus=_opt(reply.get("cpus"), int),
        os=_opt(reply.get("os"), str),
        arch=_opt(reply.get("arch"), str),
        dock=_opt(reply.get("dock"), str),
        servers=servers,
    )


def peer_info(me: ident.Identity, peer: Peer) -> tuple[Info | None, list[str] | None, float]:
    """(its details, the servers it shares, seconds the info request took). An older dock does not know `info`: details
    None, the servers from `list`. Both None: the peer cannot be reached."""
    start = time.monotonic()
    deadline = (
        start + PROBE_SECONDS
    )  # one for everything: a peer that drips bytes cannot hold the thread longer
    try:
        reply = _ask(me, peer, {"op": "info"}, deadline)
        rtt = time.monotonic() - start
        if reply.get("ok") is True and isinstance(reply.get("servers"), dict):
            details = _parse_info(reply)
            shared = sorted(details.servers)
            if reply.get("truncated") is True:  # the reply cut servers off: the full list is `list`'s
                with contextlib.suppress(MeshError, OSError):
                    listed = _ask(me, peer, {"op": "list"}, deadline).get("servers")
                    if isinstance(listed, list):
                        shared = sorted({*shared, *(n for n in listed if isinstance(n, str))})
            return details, shared, rtt
        listed = _ask(me, peer, {"op": "list"}, deadline).get("servers")
    except MeshError, OSError:
        return None, None, time.monotonic() - start
    shared = [n for n in listed if isinstance(n, str)] if isinstance(listed, list) else None
    return None, shared, rtt


_GPU_RANK = {"cuda": 0, "mps": 1, "none": 2}


def rank(cands: list[Candidate], server: str) -> list[Candidate]:
    """Best first: peers that answer `info` before older ones, then idle before busy, GPU (cuda, mps, none, unknown),
    most free memory, lowest round trip, name."""

    def key(c: Candidate):
        i = c.info
        if i is None:
            return (True, False, 3, 0, c.rtt, c.peer.name)
        busy = i.servers.get(server, (False, 0))[1] > 0
        mem = i.mem_avail if i.mem_avail is not None else -1
        return (False, busy, _GPU_RANK.get(i.gpu_kind or "", 3), -mem, c.rtt, c.peer.name)

    return sorted(cands, key=key)


def _line(server: str, c: Candidate) -> str:
    name = uimsg.sanitize(c.peer.name)
    if c.info is None:
        return f"{server}: on {name} (auto: details unknown)"
    busy = c.info.servers.get(server, (False, 0))[1] > 0
    kind = uimsg.sanitize(c.info.gpu_kind or "gpu ?")
    return f"{server}: on {name} (auto: {kind}, {'busy' if busy else 'idle'})"


def choose(
    store,
    plugin_id: str | None,
    server: str,
    approver,
    *,
    info=peer_info,
    exclude: dict[str, str] | None = None,
) -> tuple[Peer, str]:
    """The paired peer to run `server` on now, and the line that says so. Every paired peer is asked at once (at most
    PROBE_SECONDS + 0.5 s in all); the best candidate `plugin_id` may use wins: with a terminal a not yet allowed one is
    asked (a no moves on), without one only an already allowed one counts and the better ones skipped are named.
    `plugin_id` None: who may use it is settled elsewhere, the best is taken. MeshError names each peer and why it was
    ruled out; it never falls back to this machine. `exclude`: peer name -> why it was dropped already (it failed its
    check after an earlier choice); those are not asked again."""
    exclude = exclude or {}
    peers = Peers(store).list()
    if not peers:
        raise MeshError(
            f"no machines paired, so {server} cannot run anywhere (no local fallback): dock mesh pair, "
            f"or run: dock mesh use {server} --local"
        )
    me = ident.load_or_create(store)
    asked = [p for p in peers if p.name not in exclude]
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(len(asked), 64)))
    futures = {p.name: pool.submit(info, me, p) for p in asked}
    done, _ = concurrent.futures.wait(futures.values(), timeout=PROBE_SECONDS + 0.5)
    pool.shutdown(wait=False, cancel_futures=True)  # a peer that hangs ends on its own socket timeout
    out: dict[str, str] = {}
    cands: list[Candidate] = []
    for p in peers:
        if p.name in exclude:
            out[p.name] = exclude[p.name]
            continue
        fut = futures[p.name]
        details, shared, rtt = fut.result() if fut in done and not fut.exception() else (None, None, 0.0)
        shown = uimsg.sanitize(p.name)
        if shared is None:
            out[p.name] = f"{shown}: unreachable" if fut in done else f"{shown}: did not answer in time"
        elif server not in shared:
            out[p.name] = f"{shown}: isn't sharing {server}"
        else:
            cands.append(Candidate(p, details, rtt))
    routes = Routes(store)
    skipped: list[str] = []
    for c in rank(cands, server):
        shown = uimsg.sanitize(c.peer.name)
        if plugin_id is None or routes.consented(plugin_id, c.peer.name, server, c.peer.fingerprint):
            line = _line(server, c)
            return c.peer, line + "".join(f"; skipped {s}" for s in skipped)
        decision = approver.route(plugin_id, server, shown) if approver is not None else "refused"
        if decision == "yes":
            routes.allow(plugin_id, c.peer.name, server, c.peer.fingerprint)
            return c.peer, _line(server, c) + "".join(f"; skipped {s}" for s in skipped)
        if decision == "refused":
            skipped.append(
                f"{shown} ({plugin_id} is not allowed there yet: run it once in a terminal to be asked)"
            )
            out[c.peer.name] = f"{shown}: {plugin_id} has not been allowed to use {server} there"
        else:
            out[c.peer.name] = f"{shown}: {plugin_id} is not allowed to use {server} there"
    reasons = "; ".join(out[p.name] for p in peers)
    hint = (
        "; run it once as a one-shot `dock <command>` in a terminal to be asked (the answer is kept)"
        if skipped
        else ""
    )
    raise MeshError(
        f"no paired machine can run {server} now ({reasons}); it never falls back to this machine{hint}; "
        f"to run it here: dock mesh use {server} --local"
    )


def consent(store, plugin_id: str, server: str, approver=None, peer: Peer | None = None) -> Peer:
    """The peer of `server`'s route (or `peer`, an automatic route's choice), once `plugin_id` may use that server
    there: asks (approver.route) when it has not been allowed yet and keeps a yes; without an `approver` it only
    checks. MeshError when it may not."""
    peer = peer if peer is not None else route_peer(store, server)
    shown = uimsg.sanitize(peer.name)
    routes = Routes(store)
    if routes.consented(plugin_id, peer.name, server, peer.fingerprint):
        return peer
    decision = approver.route(plugin_id, server, shown) if approver is not None else "refused"
    if decision == "refused":
        raise MeshError(
            f"{plugin_id} has not been allowed to use the {server} server on {shown}: run it once as a "
            "one-shot `dock <command>` to be asked (the answer is kept)"
        )
    if decision != "yes":
        raise MeshError(f"{plugin_id} is not allowed to use the {server} server on {shown}")
    routes.allow(plugin_id, peer.name, server, peer.fingerprint)
    return peer


def ensure_forward(
    store,
    plugin_id: str | None,
    server: str,
    port: int,
    notice: Callable[[str], None],
    cancelled: Callable[[], bool],
    approver,
    running: Forwarder | None = None,
    peer: Peer | None = None,
) -> Forwarder:
    """Make sure `server` is reachable on 127.0.0.1:<port> through its route; returns the running Forwarder (`running`
    itself when it already serves this route). `approver` (approve.Approver) is asked once per (plugin, server, peer);
    `plugin_id` None: who may use it was settled already (the llm, per calling plugin).

    Raises MeshError (say it to the user) or KeyboardInterrupt (cancelled; nothing is left started).
    """
    if peer is None:  # a fixed route; `peer` given: an automatic route's choice (settled by `choose`)
        peer = (
            consent(store, plugin_id, server, approver)
            if plugin_id is not None
            else route_peer(store, server)
        )
    shown = uimsg.sanitize(peer.name)
    if cancelled():
        raise KeyboardInterrupt
    _check_peer(ident.load_or_create(store), peer, server)
    if cancelled():
        raise KeyboardInterrupt
    if running is not None:
        if running.alive and (running.peer.fingerprint, running.port, running.server) == (
            peer.fingerprint,
            port,
            server,
        ):
            return running
        running.stop()
    forwarder = Forwarder(ident.load_or_create(store), peer, server, port)
    forwarder.start()
    notice(f"using the {server} server on {shown}")
    return forwarder
