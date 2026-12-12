"""The client side of weight sharing: ask the paired peers which lock entries they have, pick one, copy what is missing.

The plugin's own `weights.lock.json` is the only authority: a peer is asked for "lock entry N", never for a name, and
every file is written by `weights.write_verified`, which checks size and hash against the lock. The size a peer
announces has to equal the lock's, or the connection is dropped. Nothing exists at a final path unless its bytes matched.
"""

from __future__ import annotations

import socket
import ssl
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from hostkit import hubpins, uimsg, weights
from hostkit.manifest import LockEntry, WeightsSpec
from hostkit.mesh import identity as ident
from hostkit.mesh import tlsctx, wire
from hostkit.mesh.forward import CONNECT_SECONDS, PROBE_SECONDS, Timed, ask
from hostkit.mesh.peers import Peer, Peers
from hostkit.mesh.wire import MeshError

IDLE_SECONDS = 30.0  # a peer that sends no byte for this long is given up on
POLL_SECONDS = 1.0  # a read waits at most this long, so `cancelled()` is looked at about once a second
PROGRESS_SECONDS = 0.1  # progress is reported at most this often (the last report always is)
MAX_OFFER_THREADS = 64
# (dock home, plugin id, paired peer fingerprints) already told "no paired machine had them"
_said_none: set[tuple[str, str, frozenset[str]]] = set()


class _Refused(MeshError):
    """The peer answered a wfetch with {"ok": false, "error": ...}."""

    def __init__(self, message: str, error: str):
        super().__init__(message)
        self.error = error


@dataclass
class Result:
    plugin: str
    peer: str | None = None  # the peer most files came from; None: nothing was copied
    copied: list[str] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (path, reason)
    bytes: int = 0
    seconds: float = 0.0
    missing_after: int = 0
    already: bool = False  # nothing was missing to begin with: no peer was contacted
    nobody: bool = False  # every paired peer answered and none had any needed file (so nothing was tried)


def offers(
    me: ident.Identity,
    peers: list[Peer],
    plugin_id: str,
    digest: str,
    n: int,
    deadline: float,
    notes: list[tuple[str, str]] | None = None,
    unreached: list[str] | None = None,
) -> list[tuple[Peer, set[int], float]]:
    """(peer, lock indexes it has verified, round trip) for each peer that shares this plugin's weights. A peer that
    is down, does not share, has other weights, is an older dock (`unknown op`) or sends a bitmap that is not exactly
    right is left out; one that has too many files to share is also added to `notes` as (peer, reason), and one that
    could not be asked (down, timed out, handshake or bitmap failed) to `unreached`."""

    def offer(p: Peer) -> tuple[Peer, set[int], float] | None:
        start = time.monotonic()
        try:
            reply = ask(me, p, {"op": "wlist", "plugin": plugin_id, "lock": digest}, deadline)
            if reply.get("ok") is False and reply.get("error") == "too many files" and notes is not None:
                notes.append((uimsg.sanitize(p.name), "too many files to share"))
            have = weights.from_bitmap(reply.get("have"), n) if reply.get("ok") is True else None
        except MeshError, OSError, ValueError:
            have = None
            if unreached is not None:
                unreached.append(p.name)
            return None
        if have is None and reply.get("ok") is True and unreached is not None:
            unreached.append(p.name)  # answered, but not with a bitmap that can be trusted
        return None if have is None else (p, have, time.monotonic() - start)

    if not peers:
        return []
    with ThreadPoolExecutor(max_workers=min(len(peers), MAX_OFFER_THREADS)) as pool:
        return [o for o in pool.map(offer, peers) if o is not None]


def choose_source(offers: list[tuple[Peer, set[int], float]], need: set[int]) -> Peer | None:
    """The peer that covers all of `need`, else the one covering most; ties go to the lower round trip, then the name."""
    best = min(
        offers,
        key=lambda o: (not need <= o[1], -len(need & o[1]), o[2], o[0].name),
        default=None,
    )
    return best[0] if best is not None and need & best[1] else None


def throttled(
    progress: Callable[[int, int, str], None], interval: float = PROGRESS_SECONDS, clock=time.monotonic
) -> Callable[[int, int, str], None]:
    """`progress` called at most once per `interval`; the first call and the one that reaches the total always go."""
    last: list[float | None] = [None]

    def report(done: int, total: int, path: str) -> None:
        now = clock()
        if done >= total or last[0] is None or now - last[0] >= interval:
            last[0] = now
            progress(done, total, path)

    return report


def chunks(tls, size: int, cancelled: Callable[[], bool], deadline: float | None) -> Iterator[bytes]:
    """Exactly the bytes after a wfetch header, up to `size`: it ends early when the peer closes. Each read waits at
    most POLL_SECONDS (less near the deadline), so `cancelled()` is looked at that often however quiet the peer is;
    the whole copy still ends at `deadline`, and a peer silent for IDLE_SECONDS is given up on."""
    left = size
    last = time.monotonic()
    while left > 0:
        if cancelled():
            raise weights.WeightError("cancelled")
        now = time.monotonic()
        if deadline is not None and now >= deadline:
            raise TimeoutError("the peer did not finish in time")
        if now - last > IDLE_SECONDS:
            raise TimeoutError("the peer sent nothing for too long")
        tls.settimeout(max(POLL_SECONDS if deadline is None else min(POLL_SECONDS, deadline - now), 0.001))
        try:
            chunk = tls.recv(min(weights.CHUNK, left))
        except TimeoutError:
            continue
        if not chunk:
            return
        last = time.monotonic()
        left -= len(chunk)
        yield chunk


def _fetch(
    me: ident.Identity,
    peer: Peer,
    plugin_id: str,
    spec: WeightsSpec,
    index: int,
    hub: Path,
    deadline: float | None,
    on_bytes: Callable[[int], None],
    cancelled: Callable[[], bool],
) -> None:
    """Copy lock entry `index` from the peer (one connection); raises on any failure, leaving no file.

    One TLS connection per file, on purpose: the gateway answers one op per connection (a wfetch ends with the
    connection, as the raw bytes carry no framing), and a handshake on a LAN costs milliseconds against files of
    megabytes to gigabytes."""
    entry = spec.lock[index]
    connect_by = time.monotonic() + CONNECT_SECONDS
    with socket.create_connection((peer.address, peer.port), CONNECT_SECONDS) as sock:
        sock.settimeout(max(min(connect_by, deadline or connect_by) - time.monotonic(), 0.001))
        tls, _ = tlsctx.client_handshake(tlsctx.client_ctx(me), sock, peer.fingerprint)
        with tls:
            if deadline is not None:
                io = Timed(tls, deadline)
            else:
                tls.settimeout(IDLE_SECONDS)
                io = tls
            wire.write_header(
                io, {"op": "wfetch", "plugin": plugin_id, "lock": spec.lock_digest, "index": index}
            )
            reply = wire.read_header(io)
            if reply.get("ok") is not True:
                error = uimsg.sanitize(str(reply.get("error")))[:60]
                raise _Refused(f"{peer.name} refused: {error}", error)
            if type(reply.get("size")) is not int or reply["size"] != entry.size:
                raise MeshError("the peer announced a size that is not the locked one")
            weights.write_verified(entry, chunks(tls, entry.size, cancelled, deadline), spec, hub, on_bytes)


def _reason(entry: LockEntry, error: BaseException) -> str:
    text = str(error) or type(error).__name__
    return uimsg.sanitize(text.removeprefix(f"{entry.path}: "))[:120]


def pull(
    store,
    plugin_id: str,
    *,
    hub: Path = weights.HUB,
    progress: Callable[[int, int, str], None] | None = None,
    deadline: float | None = None,
    cancelled: Callable[[], bool] = lambda: False,
) -> Result:
    """Copy the plugin's missing weight files from a paired peer that shares them. `deadline` is a time.monotonic()
    value that bounds all of it; `progress(done_bytes, total_bytes, path)` is called as bytes arrive. MeshError when the
    plugin declares no weights or no machine is paired; otherwise the Result says what was and was not copied."""
    start = time.monotonic()
    manifest = store.get(plugin_id)
    spec = manifest.weights
    if spec is None:
        raise MeshError(f"{manifest.id} declares no weights")
    hubpins.refresh(store, hub)  # what dock fetches is recorded as pinned by this home (never raises)
    result = Result(manifest.id)
    need = set(weights.missing(spec, hub))
    if not need:
        result.already = True
        return result
    peers = Peers(store).list()
    if not peers:
        raise MeshError("no machines paired: pair one first (dock mesh pair, then dock mesh join)")
    me = ident.load_or_create(store)
    ask_by = time.monotonic() + PROBE_SECONDS
    notes: list[tuple[str, str]] = []
    unreached: list[str] = []
    found = offers(
        me,
        peers,
        manifest.id,
        spec.lock_digest,
        len(spec.lock),
        min(ask_by, deadline or ask_by),
        notes,
        unreached,
    )
    result.nobody = not unreached and not any(need & have for _, have, _ in found)
    total = sum(spec.lock[i].size for i in need)
    done = 0
    current = [""]
    report = throttled(progress) if progress else None

    def on_bytes(n: int) -> None:
        nonlocal done
        done += n
        if report:
            report(done, total, current[0])

    failed: dict[int, str] = {}
    counts: dict[str, int] = {}
    while need and found:
        peer = choose_source(found, need)
        if peer is None:
            break
        have = next(h for p, h, _ in found if p is peer)
        found = [
            o for o in found if o[0] is not peer
        ]  # each peer is used once; a failure moves on to the next
        for index in sorted(need & have):
            if cancelled():
                break
            entry = spec.lock[index]
            current[0] = entry.path
            before = done
            try:
                _fetch(me, peer, manifest.id, spec, index, hub, deadline, on_bytes, cancelled)
            except (MeshError, OSError, ssl.SSLError, weights.WeightError, TimeoutError) as e:
                done = before  # what the failed file had counted
                failed[index] = _reason(entry, e)
                if isinstance(e, _Refused) and e.error == "not available":
                    continue  # only this file is refused (changed or gone on the peer): its other files are fine
                break  # this peer is not trusted for the rest: the next one gets what is left
            need.discard(index)
            failed.pop(index, None)
            result.copied.append(entry.path)
            result.bytes += entry.size
            counts[peer.name] = counts.get(peer.name, 0) + 1
            if cancelled():
                break
        if cancelled():
            break
    result.peer = max(counts, key=lambda n: counts[n]) if counts else None
    result.skipped = (
        [(spec.lock[i].path, failed.get(i, "no sharing peer has it")) for i in sorted(need)]
        if (result.copied or failed)
        else []
    ) + notes
    result.missing_after = len(need)
    result.seconds = time.monotonic() - start
    return result


def prefetch(
    store,
    m,
    notice: Callable[[str], None],
    limit_seconds: float | Callable[[], float],
    *,
    hub: Path = weights.HUB,
    cancelled: Callable[[], bool] = lambda: False,
) -> None:
    """Before a plugin's server starts: copy its missing weights from a sharing peer, for at most `limit_seconds`
    (0 = do nothing; a callable is read only when a copy is about to happen). Silent when nothing is missing or no
    machine is paired. "No paired machine had them" (every one answered, none had a file) is said once per process,
    plugin and set of paired machines, then the attempt is skipped; a cancelled, timed-out or failed copy is not
    remembered, so the next start tries again. Never raises: whatever goes wrong is said in the end line and the server then starts
    and downloads on its own."""
    spec = getattr(m, "weights", None)
    if spec is None:
        return
    try:
        paired = frozenset(p.fingerprint for p in Peers(store).list())
        key = (str(store.home), m.id, paired)
        if key in _said_none or not weights.missing(spec, hub) or not paired:
            return
        limit = limit_seconds() if callable(limit_seconds) else limit_seconds
        if limit <= 0:
            return
        name = uimsg.sanitize(m.id.rsplit(".", 1)[-1])
        notice(f"{name}: copying model weights from a paired machine (up to {limit:g} s)")
        res = pull(store, m.id, hub=hub, deadline=time.monotonic() + limit, cancelled=cancelled)
        if res.copied:
            what = f"copied {len(res.copied)} files from {uimsg.sanitize(res.peer or '?')}"
        elif res.nobody:
            what = "no paired machine had them"
            _said_none.add(key)
        elif cancelled():
            what = "copy cancelled"
        else:
            what = "copy did not finish"
        if res.missing_after:
            what += f"; {res.missing_after} will download on first use"
    except Exception as e:  # the start path must go on
        what = f"copy failed ({uimsg.sanitize(str(e) or type(e).__name__)[:120]}); downloading instead"
        name = uimsg.sanitize(m.id.rsplit(".", 1)[-1])
    notice(f"{name}: {what}")
