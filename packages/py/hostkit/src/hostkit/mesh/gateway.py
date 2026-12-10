"""The serving side of the mesh: a TLS 1.3 listener that lets paired machines reach this machine's model servers.

A connection is: TCP from a private address, TLS with mutual auth (the client's cert must be a paired peer's and
its fingerprint is pinned after the handshake), one JSON header frame {"op": ...}, then

  probe  -> {"ok": true, "proto": N}
  list   -> {"ok": true, "servers": [names]}
  info   -> {"ok": true, "proto": N, gpu, memory_mb, cpus, os, arch, dock, "servers": {name: {running, sessions}}}
  open   {"server": name} -> {"ok": true}, then raw bytes both ways until either side closes;
                             {"ok": false, "error": ...} and a close if the name is not shared or not running.

Only 127.0.0.1:<port> of a shared name is ever dialled; the client never names a host or a port. One line is logged
per connection (peer, op, server, byte counts, duration), never a byte of what was piped; the lines of connections that
never became a peer are logged once per source and a few seconds.

Budgets: connections that have not finished the handshake share a small pool and each source address has a few of
them, so a host that only opens sockets cannot starve the paired peers; authenticated sessions have their own cap, an
idle limit, and end within a refresh period of the peer being forgotten.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import logging
import ssl
import struct
import threading
import time
from collections import Counter
from collections.abc import Callable

from hostkit import uimsg
from hostkit.mesh import hostinfo, tlsctx
from hostkit.mesh import identity as ident
from hostkit.mesh.peers import Peers
from hostkit.mesh.wire import DEFAULT_PORT, MAX_HEADER, MESH_PROTO, MeshError

HEADER_SECONDS = 5.0  # to send the header after the handshake
HANDSHAKE_SECONDS = 2.0  # a peer on a LAN needs milliseconds; anything slower is holding a slot
SHUTDOWN_SECONDS = 2.0  # to finish closing a TLS session
CONNECT_SECONDS = 3.0  # to reach the local server
ENSURE_SECONDS = (
    90.0  # to start a server that is down (the runner passes the plugins' own start_timeout + a margin)
)
FAILED_START_SECONDS = 30.0  # a server that failed to start is answered "not running" at once for this long
MAX_CONNECTIONS = 32  # authenticated sessions
MAX_UNAUTH = 16  # connections still in the handshake, all sources together
MAX_UNAUTH_PER_IP = 4  # ... and from one source
IDLE_SECONDS = 300.0  # a pipe that moves no byte either way for this long is closed
CLOSE_SECONDS = 3.0  # close() waits this long for sessions to end
# The detectors run one after another, each behind its own 2 s timeout (hostinfo.TIMEOUT_SECONDS) that nulls only its
# own fields; this bound covers the slowest sequence (up to 3 tools). A warm reply comes from hostinfo's cache well
# within 1 s; only a cold first call can take longer.
DETAILS_SECONDS = 8.0
RUNNING_SECONDS = 0.2  # a shared server that does not accept a connection within this is "not running"
LOG_SECONDS = 10.0  # a source that never became a peer is logged once per this
MAX_INFO_SERVERS = 64  # shared servers named in one info reply
CHUNK = 64 * 1024
REFRESH_SECONDS = (
    2.0  # how often the peers are re-read: a new cert is loaded, a forgotten peer's sessions are cut
)

log = logging.getLogger("dock.mesh.gateway")

_PRIVATE = tuple(
    ipaddress.ip_network(n)
    for n in (
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "169.254.0.0/16",  # loopback, RFC 1918, link-local
        "::1/128",
        "fe80::/10",
        "fc00::/7",  # loopback, link-local, unique local
    )
)


def _source_key(host: str) -> str:
    """The address a limit is counted by: an IPv4 address and its ::ffff: form are one source."""
    try:
        addr = ipaddress.ip_address(host.partition("%")[0])
    except ValueError:
        return host
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return str(addr)


def is_private_source(host: str) -> bool:
    """Whether `host` is a loopback, RFC 1918, link-local or ULA address. Anything else, or text that is no address, is not."""
    try:
        addr = ipaddress.ip_address(host.partition("%")[0])  # an fe80:: address may carry a %zone
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return any(addr in net for net in _PRIVATE if net.version == addr.version)


async def _read_header(reader: asyncio.StreamReader) -> dict:
    (size,) = struct.unpack(">H", await reader.readexactly(2))
    if size == 0 or size > MAX_HEADER:
        raise MeshError(f"header length {size} is outside 1..{MAX_HEADER}")
    try:
        obj = json.loads((await reader.readexactly(size)).decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as e:  # "[[[[..." nests past the parser's limit
        raise MeshError("header is not JSON") from e
    if not isinstance(obj, dict):
        raise MeshError("header is not a JSON object")
    return obj


async def _write_header(writer: asyncio.StreamWriter, obj: dict) -> None:
    raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    writer.write(struct.pack(">H", len(raw)) + raw)
    await writer.drain()


async def _close(writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(Exception):
        writer.close()
        await asyncio.wait_for(writer.wait_closed(), 2.0)


async def _in_daemon_thread(fn: Callable, *args):
    """fn(*args) in a daemon thread, awaited. Unlike to_thread, a call nobody waits for any more (it timed out, the
    gateway is closing) does not hold the process back: the default executor is joined when the loop shuts down."""
    loop = asyncio.get_running_loop()
    fut = loop.create_future()

    def done(result, error) -> None:
        if not fut.done():
            fut.set_exception(error) if error is not None else fut.set_result(result)

    def run() -> None:
        try:
            result, error = fn(*args), None
        except BaseException as e:
            result, error = None, e
        with contextlib.suppress(RuntimeError):  # the loop is closed: nobody waits for it
            loop.call_soon_threadsafe(done, result, error)

    threading.Thread(target=run, daemon=True, name="mesh-ensure").start()
    return await fut


class Gateway:
    """`shared` maps a server name to its local port. `resolve(name)` (optional) gives the port again when a session
    opens (None: not running any more). `ensure(name)` (optional, blocking, run in a thread) is called when a shared
    server does not answer, to start it if it may be started; it must not ask anything."""

    def __init__(
        self,
        identity: ident.Identity,
        peers: Peers,
        shared: dict[str, int],
        *,
        port: int = DEFAULT_PORT,
        bind: str = "0.0.0.0",
        ensure: Callable[[str], None] | None = None,
        resolve: Callable[[str], int | None] | None = None,
        emit: Callable[[str], None] | None = None,
        max_connections: int = MAX_CONNECTIONS,
        max_unauth: int = MAX_UNAUTH,
        max_unauth_per_ip: int = MAX_UNAUTH_PER_IP,
        header_seconds: float = HEADER_SECONDS,
        handshake_seconds: float = HANDSHAKE_SECONDS,
        idle_seconds: float = IDLE_SECONDS,
        refresh_seconds: float = REFRESH_SECONDS,
        ensure_seconds: float = ENSURE_SECONDS,
        failed_seconds: float = FAILED_START_SECONDS,
        log_seconds: float = LOG_SECONDS,
        details: Callable[[], dict] | None = None,
        details_seconds: float = DETAILS_SECONDS,
    ):
        self.identity, self.peers, self.shared = identity, peers, dict(shared)
        self.port, self.bind, self.ensure, self.resolve = port, bind, ensure, resolve
        self.emit = emit or log.info
        self.max_connections, self.max_unauth, self.max_unauth_per_ip = (
            max_connections,
            max_unauth,
            max_unauth_per_ip,
        )
        self.header_seconds, self.handshake_seconds, self.idle_seconds = (
            header_seconds,
            handshake_seconds,
            idle_seconds,
        )
        self.refresh_seconds, self.ensure_seconds, self.failed_seconds = (
            refresh_seconds,
            ensure_seconds,
            failed_seconds,
        )
        self.log_seconds = log_seconds
        self.details, self.details_seconds = details or _host_details, details_seconds
        self.sessions: Counter[str] = Counter()  # server name -> open sessions
        self.active = 0  # authenticated sessions
        self._unauth = 0
        self._per_ip: Counter[str] = Counter()
        self._tasks: dict[
            asyncio.Task, str | None
        ] = {}  # every connection's handler -> its peer's fingerprint once known
        self._failed: dict[str, float] = {}  # server name -> when a failed start stops being remembered
        self._logged: dict[str, float] = {}  # source -> when its last line was logged
        self._suppressed: Counter[str] = Counter()
        self._server: asyncio.Server | None = None
        self._ctx: ssl.SSLContext | None = None
        self._loaded: set[str] = set()
        self._refresher: asyncio.Task | None = None

    # lifecycle ---------------------------------------------------------------------------------------------------
    def _pems(self) -> list[str]:
        return [p.cert_pem for p in self.peers.list() if p.cert_pem]

    def _refresh(self) -> None:
        assert self._ctx is not None
        for pem in self._pems():
            if pem not in self._loaded:
                self._ctx.load_verify_locations(cadata=pem)
                self._loaded.add(pem)

    def _drop_forgotten(self) -> None:
        """End the sessions of a peer that is not paired any more (the pin was only checked when it connected)."""
        paired = {p.fingerprint for p in self.peers.list()}
        for task, fp in list(self._tasks.items()):
            if fp is not None and fp not in paired:
                task.cancel()

    async def _keep_fresh(self) -> None:
        while True:
            await asyncio.sleep(self.refresh_seconds)
            with contextlib.suppress(MeshError, ssl.SSLError, OSError):
                self._refresh()
            with contextlib.suppress(MeshError, OSError):
                self._drop_forgotten()

    async def start(self) -> None:
        self._ctx = tlsctx.server_ctx(self.identity, [])
        self._refresh()
        self._server = await asyncio.start_server(self._handle, self.bind, self.port)
        self.port = self._server.sockets[0].getsockname()[1]
        self._refresher = asyncio.create_task(self._keep_fresh())

    async def close(self) -> None:
        """Stop listening and end every session; returns within about CLOSE_SECONDS whatever the peers do."""
        if self._refresher is not None:
            self._refresher.cancel()
        if self._server is None:
            return
        self._server.close()
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=CLOSE_SECONDS)
        self._server.close_clients()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._server.wait_closed(), CLOSE_SECONDS)

    async def serve_forever(self) -> None:
        assert self._server is not None
        await self._server.serve_forever()

    # one connection ----------------------------------------------------------------------------------------------
    def _log_note(self, source: str) -> str | None:
        """For a line about a connection that never became a peer: None when this source was logged lately, else
        the text to append (how many lines were left out since)."""
        now = time.monotonic()
        last = self._logged.get(source)
        if last is not None and now - last < self.log_seconds:
            self._suppressed[source] += 1
            return None
        if len(self._logged) > 512:  # a sweep of addresses must not grow the table
            self._logged = {k: t for k, t in self._logged.items() if now - t < self.log_seconds}
            self._suppressed = Counter({k: n for k, n in self._suppressed.items() if k in self._logged})
        self._logged[source] = now
        left_out = self._suppressed.pop(source, 0)
        return f" (+{left_out} more from this source not logged)" if left_out else ""

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        started = time.monotonic()
        task = asyncio.current_task()
        assert task is not None
        self._tasks[task] = None
        peername = writer.get_extra_info("peername")
        host = str(peername[0]) if peername else ""
        source = _source_key(host)
        who, op, name, sent, got, note = "-", "-", "-", 0, 0, ""
        pre = counted = False
        try:
            if not is_private_source(host):
                note = "refused: source address is not private"
                return
            if self._unauth >= self.max_unauth or self._per_ip[source] >= self.max_unauth_per_ip:
                note = "refused: too many connections that have not finished the handshake"
                return
            self._unauth += 1
            self._per_ip[source] += 1
            pre = True
            assert self._ctx is not None
            await writer.start_tls(
                self._ctx, ssl_handshake_timeout=self.handshake_seconds, ssl_shutdown_timeout=SHUTDOWN_SECONDS
            )
            ssl_obj = writer.get_extra_info("ssl_object")
            by_fp = {p.fingerprint: p for p in self.peers.list()}
            fp = tlsctx.verify_pinned(ssl_obj, set(by_fp))
            who = by_fp[fp].name
            self._release_pre(source)
            pre = False
            if self.active >= self.max_connections:
                note = "refused: too many sessions"
                return
            self.active += 1
            counted = True
            self._tasks[task] = fp
            header = await asyncio.wait_for(_read_header(reader), self.header_seconds)
            op = str(header.get("op"))[:16]
            if op == "probe":
                await _write_header(writer, {"ok": True, "proto": MESH_PROTO})
            elif op == "list":
                await _write_header(writer, {"ok": True, "servers": sorted(self.shared)})
            elif op == "info":
                await _write_header(writer, await self._info())
            elif op == "open":
                name = str(header.get("server"))[:64]
                sent, got, note = await self._open(name, reader, writer)
            else:
                await _write_header(writer, {"ok": False, "error": "unknown op"})
                note = "unknown op"
        except asyncio.CancelledError:
            note = "closed: the gateway is stopping or the peer was forgotten"
            raise
        except (MeshError, ssl.SSLError, OSError, TimeoutError, asyncio.IncompleteReadError) as e:
            note = f"closed: {type(e).__name__}" + (f" {e}" if isinstance(e, MeshError) else "")
        finally:
            try:
                extra = self._log_note(source) if who == "-" else ""
                if extra is not None:
                    self.emit(
                        uimsg.sanitize(
                            f"mesh: peer={who} op={op} server={name} in={sent} out={got} "
                            f"time={time.monotonic() - started:.2f}s" + (f" {note}" if note else "") + extra
                        )
                    )
                await _close(writer)
            finally:  # the slot is given back once the transport is closed (or its bounded close gave up)
                if pre:
                    self._release_pre(source)
                if counted:
                    self.active -= 1
                self._tasks.pop(task, None)

    def _release_pre(self, source: str) -> None:
        self._unauth -= 1
        self._per_ip[source] -= 1
        if self._per_ip[source] <= 0:
            del self._per_ip[source]

    async def _connect_local(self, name: str, port: int):
        try:
            return await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), CONNECT_SECONDS)
        except OSError, TimeoutError:
            if self.ensure is None or self._failed.get(name, 0.0) > time.monotonic():
                return None
        try:
            await asyncio.wait_for(_in_daemon_thread(self.ensure, name), self.ensure_seconds)
            return await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), CONNECT_SECONDS)
        except (
            Exception
        ):  # whatever went wrong starting it: it is not running, and not worth another try for a while
            self._failed[name] = time.monotonic() + self.failed_seconds
            return None

    def _port_now(self, name: str) -> int | None:
        port = self.shared.get(name)
        if port is None or self.resolve is None:
            return port
        try:
            return self.resolve(name)
        except Exception:  # the manifest cannot be read: not running
            return None

    async def _open(
        self, name: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> tuple[int, int, str]:
        if name not in self.shared:
            await _write_header(writer, {"ok": False, "error": "not shared"})
            return 0, 0, "not shared"
        port = self._port_now(name)
        local = await self._connect_local(name, port) if port is not None else None
        if local is None:
            await _write_header(writer, {"ok": False, "error": "not running"})
            return 0, 0, "not running"
        lreader, lwriter = local
        self.sessions[name] += 1
        try:
            await _write_header(writer, {"ok": True})
            up, down = await _pipe(reader, writer, lreader, lwriter, self.idle_seconds)
        finally:
            self.sessions[name] -= 1
            if self.sessions[name] <= 0:
                del self.sessions[name]
            await _close(lwriter)
        return up, down, ""

    async def _running(self, name: str) -> bool:
        port = self._port_now(name)
        if port is None:
            return False
        try:
            _, w = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), RUNNING_SECONDS)
        except OSError, TimeoutError:
            return False
        await _close(w)
        return True

    async def _info(self) -> dict:
        """The reply to `info`: what the machine is, and for each shared server whether it runs and its sessions."""
        try:
            details = await asyncio.wait_for(_in_daemon_thread(self.details), self.details_seconds)
        except Exception:  # a detector failed or hung: its values are unknown, the reply still goes
            details = {}
        names = sorted(self.shared)[:MAX_INFO_SERVERS]
        running = await asyncio.gather(*(self._running(n) for n in names))
        servers: dict[str, dict] = {}
        truncated = len(self.shared) > len(names)
        for n, r in zip(names, running, strict=True):
            key = _cut(n, 64) or ""
            if key in servers:  # two names alike once printable: show one, say the list is not complete
                truncated = True
                continue
            servers[key] = {"running": r, "sessions": self.sessions.get(n, 0)}
        return _info_reply(details, servers, truncated)


def _cut(value, limit: int) -> str | None:
    return uimsg.sanitize(value)[:limit] if isinstance(value, str) else None


def _int(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _host_details() -> dict:
    return {**hostinfo.facts(), "available_mb": hostinfo.current_available_mb()}


def _info_reply(details: dict, servers: dict[str, dict], truncated: bool) -> dict:
    """The info reply from raw detector values: each is type-checked and cut, a bad one is null; servers are dropped
    from the end until the encoded reply fits MAX_HEADER."""
    gpu = details.get("gpu") if isinstance(details.get("gpu"), dict) else {}
    kind = gpu.get("kind")
    reply: dict = {
        "ok": True,
        "proto": MESH_PROTO,
        "gpu": {
            "kind": kind if kind in ("cuda", "mps", "none") else None,
            "name": _cut(gpu.get("name"), 64),
            "memory_mb": _int(gpu.get("memory_mb")),
        },
        "memory_mb": {
            "total": _int(details.get("memory_total_mb")),
            "available": _int(details.get("available_mb")),
        },
        "cpus": _int(details.get("cpus")),
        "os": _cut(details.get("os"), 32),
        "arch": _cut(details.get("arch"), 32),
        "dock": _cut(details.get("dock"), 32),
        "servers": dict(servers),
    }
    if truncated:
        reply["truncated"] = True
    while len(json.dumps(reply, separators=(",", ":")).encode("utf-8")) > MAX_HEADER and reply["servers"]:
        reply["servers"].popitem()
        reply["truncated"] = True
    return reply


async def _pipe(reader, writer, lreader, lwriter, idle: float) -> tuple[int, int]:
    """Copy both ways until one side ends; returns (bytes to the server, bytes from it).

    There is no half-close: asyncio's TLS transport drops everything it is asked to write once the client's EOF
    (close_notify or FIN) has arrived, so a reply could not be carried back after it anyway. The session also ends
    when no byte moved either way for `idle` seconds, or on an error."""
    count = [0, 0]
    last = [time.monotonic()]

    async def copy(src, dst, i: int) -> None:
        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(src.read(CHUNK), idle)
                except TimeoutError:
                    if time.monotonic() - last[0] < idle:  # the other direction is moving
                        continue
                    return
                if not chunk:
                    return
                last[0] = time.monotonic()
                count[i] += len(chunk)
                dst.write(chunk)
                await asyncio.wait_for(dst.drain(), idle)
        except OSError, ssl.SSLError, TimeoutError:
            pass

    tasks = [asyncio.create_task(copy(reader, lwriter, 0)), asyncio.create_task(copy(lreader, writer, 1))]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    return count[0], count[1]
