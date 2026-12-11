"""The serving side of the mesh: a TLS 1.3 listener that lets paired machines reach this machine's model servers.

A connection is: TCP from a private address, TLS with mutual auth (the client's cert must be a paired peer's and
its fingerprint is pinned after the handshake), one JSON header frame {"op": ...}, then

  probe  -> {"ok": true, "proto": N}
  list   -> {"ok": true, "servers": [names]}
  info   -> {"ok": true, "proto": N, gpu, memory_mb, cpus, os, arch, dock, "servers": {name: {running, sessions}}}
  open   {"server": name} -> {"ok": true}, then raw bytes both ways until either side closes;
                             {"ok": false, "error": ...} and a close if the name is not shared or not running.
  wlist  {"plugin", "lock"} -> {"ok": true, "have": <hex bitmap of the verified lock entries>}
  wfetch {"plugin", "lock", "index"} -> {"ok": true, "size": N}, then exactly N raw bytes of that lock entry;
                             both answer {"ok": false, "error": ...} when weight sharing is off, the plugin or lock
                             is not ours, the index is not in the lock, or the file is not verified and unchanged.

  jcheck, jsubmit, jput, jstart, jlist, jlog, jouts, jget, jcancel, jrm, jretry: jobs sent by a paired peer, see mesh/jobops.py; they answer
                             {"ok": false, "error": "not shared"} unless `dock mesh share jobs` is on.

The weight ops carry a lock index, never a path. They run after the pin check, only while `dock mesh share weights`
is on (read per request), and a file is sent only when its resolved path is inside its allowed root, it opens by
walking down from the root with O_NOFOLLOW at every step, and its size and mtime still equal what was hashed (the memo
is filled by a background pass at start). Weight transfers have their own caps (4 at once, 2 per peer, then "busy") and
a minimum average rate, so a slow reader cannot keep a slot.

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
import os
import re
import ssl
import stat
import struct
import threading
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from hostkit import uimsg, weights
from hostkit.manifest import ManifestError, WeightsSpec
from hostkit.mesh import hostinfo, jobops, tlsctx
from hostkit.mesh import identity as ident
from hostkit.mesh.jobs import JobRunner, JobStore
from hostkit.mesh.peers import Peers
from hostkit.mesh.share import ShareSettings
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
WEIGHT_CHUNK = 1 << 20  # bytes of a weight file read and sent at a time
MAX_PLUGIN_ID = 128
MAX_BITMAP_HEX = weights.MAX_SHARED_FILES // 4  # a wlist reply must fit MAX_HEADER
MAX_WEIGHT_TRANSFERS = 4  # wfetch in progress, all peers together; more are answered "busy"
MAX_WEIGHT_PER_PEER = 2  # ... and from one peer
MIN_WEIGHT_RATE = (
    64 * 1024.0
)  # bytes/s: after WEIGHT_RATE_GRACE seconds a transfer whose average is lower is cut
WEIGHT_RATE_GRACE = 30.0
REVERIFY_SECONDS = 30.0  # a wlist re-runs the verify pass (in the background) at most this often
_HEX64 = re.compile(r"[0-9a-f]{64}")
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


def _open_below(root: Path, parts: tuple[str, ...]) -> int:
    """Open root/parts/... for reading without following a link at any step: the root is opened, then each folder
    relative to its parent's descriptor, all with O_NOFOLLOW. O_NONBLOCK keeps a FIFO from blocking the thread."""
    folder = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    cur = os.open(root, folder)
    try:
        for part in parts[:-1]:
            nxt = os.open(part, folder, dir_fd=cur)
            os.close(cur)
            cur = nxt
        return os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=cur)
    finally:
        os.close(cur)


class _WeightFile:
    """A weight file opened for one transfer. open, read and close run in worker threads under one lock, so a close
    waits for a call in progress: the descriptor is never closed under a thread that reads it, and an open the
    transfer was cancelled in the middle of still ends in a close (or finds the file already closed and opens nothing)."""

    def __init__(self, gateway: Gateway, spec: WeightsSpec, index: int):
        self._gateway, self._spec, self._index = gateway, spec, index
        self._lock = threading.Lock()
        self._fd: int | None = None
        self._closed = False

    def open(self) -> int | None:
        """The file's size, or None when it cannot be served."""
        with self._lock:
            if self._closed:
                return None
            opened = self._gateway._open_weight(self._spec, self._index)
            if opened is None:
                return None
            self._fd = opened[0]
            return opened[1]

    def read(self, n: int) -> bytes:
        with self._lock:
            if self._closed or self._fd is None:
                return b""
            return os.read(self._fd, n)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None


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
        store=None,
        hub: Path = weights.HUB,
        max_weight_transfers: int = MAX_WEIGHT_TRANSFERS,
        max_weight_per_peer: int = MAX_WEIGHT_PER_PEER,
        min_weight_rate: float = MIN_WEIGHT_RATE,
        weight_rate_grace: float = WEIGHT_RATE_GRACE,
        jobstore: JobStore | None = None,
        job_runner: JobRunner | None = None,
    ):
        self.store, self.hub = store, hub
        self.jobstore, self.job_runner = jobstore, job_runner
        self.verified = weights.Verified(store) if store is not None else None
        self.verify_done = threading.Event()  # set when a verify pass has finished
        self._verify_running = False
        self._verify_lock = threading.Lock()  # guards check-and-set of _verify_running
        self._stop = threading.Event()  # set by close(): a verify pass ends between files
        self._verify_at = 0.0
        # weight transfers have their own caps: they are long, and must not starve (or be starved by) the sessions
        self.max_weight_transfers, self.max_weight_per_peer = max_weight_transfers, max_weight_per_peer
        self.min_weight_rate, self.weight_rate_grace = min_weight_rate, weight_rate_grace
        self._wf_total = 0
        self._wf_per: Counter[str] = Counter()  # peer fingerprint -> weight transfers in progress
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
        self._start_verify()

    async def close(self) -> None:
        """Stop listening and end every session; returns within about CLOSE_SECONDS whatever the peers do."""
        self._stop.set()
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

    # weights -----------------------------------------------------------------------------------------------------
    def _start_verify(self) -> None:
        """Hash the declared weight files of the installed plugins in a daemon thread, one pass at a time; wlist and
        wfetch answer from the memo it fills. A call while a pass runs does nothing; `verify_done` is set only when a
        pass ends. Nothing declares weights: it ends after reading the manifests."""
        if self.store is None:
            self.verify_done.set()
            return
        with self._verify_lock:
            if self._verify_running:
                return
            self._verify_running = True
            self._verify_at = time.monotonic()

        def run() -> None:
            try:
                self._verify_pass()
            except Exception as e:  # a damaged index or memo: the next pass tries again
                self.emit(f"mesh: weight verification failed: {type(e).__name__}")
            finally:
                with self._verify_lock:
                    self._verify_running = False
                self.verify_done.set()

        threading.Thread(target=run, daemon=True, name="mesh-verify").start()

    def _verify_pass(self) -> None:
        try:
            on = ShareSettings(self.store).weights()
        except MeshError:
            on = False
        if (
            not on
        ):  # nothing is shared: the first wlist after it is turned on starts a pass (REVERIFY_SECONDS)
            return
        files, seen, complete = 0, set[str](), True
        for pid in self.store.index():
            if self._stop.is_set():
                return
            try:
                spec = self.store.get(pid).weights
                if spec is not None:
                    files += len(
                        weights.local_have(spec, self.hub, self.verified, stop=self._stop.is_set, seen=seen)
                    )
            except ManifestError:
                continue
            except Exception:  # one bad plugin must not stop the others; its memo entries are kept
                complete = False
        if self._stop.is_set():
            return
        if complete:
            self.verified.prune(seen)
        if files:
            self.emit(f"mesh: verified {files} weight files")

    def _weight_target(self, header: dict, with_index: bool) -> tuple[dict | None, WeightsSpec | None, int]:
        """Check a wlist/wfetch request: (a refusal or None, the plugin's weights, the lock index)."""

        def refuse(error: str):
            return {"ok": False, "error": error}, None, -1

        if self.store is None:
            return refuse("not shared")
        try:
            on = ShareSettings(self.store).weights()
        except MeshError:
            on = False
        if not on:
            return refuse("not shared")
        plugin, lock, index = header.get("plugin"), header.get("lock"), header.get("index")
        if not isinstance(plugin, str) or not 0 < len(plugin) <= MAX_PLUGIN_ID:
            return refuse("bad request")
        if not isinstance(lock, str) or not _HEX64.fullmatch(lock):
            return refuse("bad request")
        try:
            spec = self.store.get(plugin).weights
        except Exception:  # not installed, or a manifest that no longer loads
            return refuse("unknown plugin")
        if spec is None:
            return refuse("unknown plugin")
        if lock != spec.lock_digest:
            return refuse("different weights")
        if with_index and (type(index) is not int or not 0 <= index < len(spec.lock)):
            return refuse("bad index")
        return None, spec, index if with_index and isinstance(index, int) else -1

    def _wlist(self, header: dict) -> dict:
        refusal, spec, _ = self._weight_target(header, False)
        if refusal or spec is None:
            return refusal or {"ok": False, "error": "unknown plugin"}
        now = time.monotonic()
        if not self._verify_running and now - self._verify_at > REVERIFY_SECONDS:
            self._start_verify()
        have = weights.to_bitmap(weights.cached_have(spec, self.hub, self.verified), len(spec.lock))
        if len(have) > MAX_BITMAP_HEX:
            return {"ok": False, "error": "too many files"}
        return {"ok": True, "have": have}

    def _open_weight(self, spec: WeightsSpec, index: int) -> tuple[int, int] | None:
        """(an open descriptor, its size) of lock entry `index`, or None. The resolved path must be inside its
        allowed root and in the memo. The file is then opened by walking down from a descriptor of the root, one
        folder at a time with O_NOFOLLOW (see _open_below), so a folder swapped for a link after the checks cannot lead
        outside the root; its fstat must still equal the memo's size and mtime and it must be a regular file."""
        entry = spec.lock[index]
        try:
            resolved = weights.final_path(spec, entry, self.hub).resolve(strict=True)
            root = weights.containing_root(spec, entry, self.hub, resolved)
            if root is None:
                return None
            known = self.verified.memo.get(str(resolved))
            if not known or known[2] != weights.expected_hash(entry) or known[0] != entry.size:
                return None
            parts = resolved.relative_to(root).parts
            if not parts:
                return None
            fd = _open_below(root, parts)
        except OSError, weights.WeightError:
            return None
        try:
            st = os.fstat(fd)
        except OSError:
            os.close(fd)
            return None
        if not stat.S_ISREG(st.st_mode) or st.st_size != known[0] or st.st_mtime_ns != known[1]:
            os.close(fd)
            return None
        return fd, st.st_size

    # transfer slots (weights and jobs share them) ------------------------------------------------------------------
    def _take_slot(self, fp: str) -> bool:
        """Count one more transfer for peer `fp`, or False when the caps are reached ("busy"). No await between the
        check and the count: they cannot disagree."""
        if self._wf_total >= self.max_weight_transfers or self._wf_per[fp] >= self.max_weight_per_peer:
            return False
        self._wf_total += 1
        self._wf_per[fp] += 1
        return True

    def _free_slot(self, fp: str) -> None:
        self._wf_total -= 1
        self._wf_per[fp] -= 1
        if self._wf_per[fp] <= 0:
            del self._wf_per[fp]

    def _too_slow(self, done: int, total: int, started: float) -> bool:
        """Whether a transfer with `done` of `total` bytes moved since `started` (monotonic) must be cut: past the
        grace period its average rate is under the minimum. An idle limit alone lets a peer that drips bytes keep
        its slot for ever."""
        elapsed = time.monotonic() - started
        return done < total and elapsed > self.weight_rate_grace and done / elapsed < self.min_weight_rate

    async def _wfetch(self, header: dict, writer: asyncio.StreamWriter, fp: str, count: list[int]) -> str:
        """Send {"ok": true, "size": N} and N raw bytes of a lock entry; returns the log note. `count[0]` is the
        number of file bytes sent so far, kept up to date for the log line even when this is cancelled or fails."""
        refusal, spec, index = await asyncio.to_thread(self._weight_target, header, True)
        if refusal is None and spec is None:
            refusal = {"ok": False, "error": "unknown plugin"}
        if refusal is None and not self._take_slot(fp):
            refusal = {"ok": False, "error": "busy"}
        if refusal is not None or spec is None:
            refusal = refusal or {"ok": False, "error": "unknown plugin"}
            await _write_header(writer, refusal)
            return str(refusal["error"])
        source = _WeightFile(self, spec, index)
        try:
            size = await asyncio.to_thread(source.open)
            if size is None:
                await _write_header(writer, {"ok": False, "error": "not available"})
                return "not available"
            await _write_header(writer, {"ok": True, "size": size})
            started = time.monotonic()
            while count[0] < size:
                chunk = await asyncio.to_thread(source.read, min(WEIGHT_CHUNK, size - count[0]))
                if not chunk:
                    return "closed: the file ended early"
                writer.write(chunk)
                await asyncio.wait_for(writer.drain(), self.idle_seconds)
                count[0] += len(chunk)
                if self._too_slow(count[0], size, started):
                    return "closed: too slow"
        finally:
            self._free_slot(fp)
            # a worker thread may still be inside open or read (this was cancelled): the close waits for it
            threading.Thread(target=source.close, daemon=True, name="mesh-wclose").start()
        return ""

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
        wf_sent = [0]  # file bytes a wfetch has sent, however it ended
        job_io = [0, 0]  # bytes a job op received from the peer and sent to it, however it ended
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
            elif op == "wlist":
                if isinstance(header.get("plugin"), str):
                    name = header["plugin"][:MAX_PLUGIN_ID]
                await _write_header(writer, await asyncio.to_thread(self._wlist, header))
            elif op == "wfetch":
                if isinstance(header.get("plugin"), str):
                    name = header["plugin"][:MAX_PLUGIN_ID]
                note = await self._wfetch(header, writer, fp, wf_sent)
            elif op in jobops.OPS:
                note = await jobops.handle(self, op, header, reader, writer, fp, job_io)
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
                if op == "wfetch":
                    got = wf_sent[0]
                elif op in jobops.OPS:
                    sent, got = job_io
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
