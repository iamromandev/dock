"""Pairing: two machines learn each other's cert fingerprint, authenticated by a 6-digit code read off one screen.

Design (the primitives are the libraries' own; nothing is invented here):
  1. The host listens with TLS 1.3 and shows a fresh code. The joiner connects, WITHOUT verifying the cert (it has
     nothing to verify it against yet) and sends its own cert in-band: Python's ssl cannot read an unverified
     client cert, so the joiner's cert travels in the first SPAKE2 message instead of in the TLS handshake.
  2. SPAKE2 (host = A, joiner = B, both ids "dock-mesh-pair-v1") turns the code into a shared key K. The code is
     never sent, and a listener cannot test guesses offline: each guess costs one confirmation with the host.
  3. Each side proves it holds K with HMAC-SHA256(K, "confirm" | role | fp_host | fp_join | label). fp_host is the
     fingerprint of the cert the joiner actually saw in TLS; fp_join is the fingerprint of the cert the host was
     handed. A man in the middle has to present its own cert to the joiner, so its fingerprint differs from the one
     the host puts in its MAC, and the confirmation fails. The joiner confirms first; the host answers only after
     it has checked that, so a wrong code learns nothing from the host's MAC.
  4. Only then do the machines swap name, protocol number and port; the host stores the joiner, says "done", and the
     joiner stores the host (so a dropped connection leaves neither or both), each with the pinned fingerprint. Later connections are mutual TLS pinned to those fingerprints (tlsctx).

Every failed confirmation counts as a try (noise that never gets that far does not); the pairing ends after `max_tries` of them, after `timeout` seconds, or
at the first success. A code is therefore used at most once.
"""

from __future__ import annotations

import base64
import contextlib
import hmac
import re
import secrets
import socket
import ssl
import threading
import time
from collections.abc import Callable

from cryptography import x509
from spake2 import SPAKE2_A, SPAKE2_B

from hostkit import uimsg
from hostkit.mesh import identity as ident
from hostkit.mesh import tlsctx, wire
from hostkit.mesh.peers import Peer, Peers, check_name
from hostkit.mesh.wire import MeshError

LABEL = b"dock-mesh-pair-v1"
CONN_TIMEOUT = 5.0  # seconds one connection may take IN TOTAL (an absolute deadline, not per read); also the joiner's per-step timeout
MAX_CONNECTIONS = 8  # connections served at once; more are dropped
_CODE = re.compile(r"[0-9]{6}")


class PairingFailed(MeshError):
    """The code was right but the pairing cannot finish (protocol, name): it ends, and the code is spent."""


def new_code() -> str:
    return f"{secrets.randbelow(10**6):06d}"


def _confirm(key: bytes, role: bytes, fp_host: str, fp_join: str) -> str:
    msg = b"|".join([b"confirm", role, fp_host.encode(), fp_join.encode(), LABEL])
    return hmac.new(key, msg, "sha256").hexdigest()


def _same(a: object, b: str) -> bool:
    return isinstance(a, str) and hmac.compare_digest(a.encode(), b.encode())


def _hex(msg: dict, key: str) -> bytes:
    try:
        return bytes.fromhex(msg[key])
    except (KeyError, ValueError, TypeError) as e:
        raise MeshError(f"bad '{key}' field") from e


def _expect(msg: dict, kind: str) -> dict:
    if msg.get("t") != kind:
        raise MeshError(f"expected '{kind}', got '{msg.get('t')}'")
    return msg


def _port(value: object) -> int:
    if type(value) is not int or not 1 <= value <= 65535:
        raise MeshError("bad port")
    return value


def _proto(value: object) -> int:
    if type(value) is not int:
        raise MeshError("bad protocol number")
    return value


def _mismatch(name: str, theirs: int, mine: int) -> str:
    return f"{name} runs mesh protocol {theirs}, this machine {mine}: update dock"


def _cert_pem(der: bytes) -> str:
    return ssl.DER_cert_to_PEM_cert(der)


# --- host ------------------------------------------------------------------------------------------------------
class _Window:
    """What the connection threads of one pairing window share: the tries, the outcome and who may commit."""

    def __init__(self, max_tries: int):
        self.max_tries = max_tries
        self.tries = 0
        self.exhausted = False
        self.outcome: Peer | PairingFailed | None = None
        self.done = threading.Event()
        self.commit = threading.Lock()  # one joiner at a time past the confirmation: a code is used once
        self._lock = threading.Lock()  # the counters and the outcome
        self.guards: set[socket.socket] = set()
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)

    def bad_code(self) -> None:
        """Count a wrong confirmation. Call it BEFORE any reply is written: a client that resets must still count."""
        with self._lock:
            self.tries += 1
            if self.tries >= self.max_tries:
                self.exhausted = True
                self.done.set()

    def finish(self, outcome: Peer | PairingFailed) -> None:
        with self._lock:
            if self.outcome is None:
                self.outcome = outcome
                self.done.set()

    def cancel_all(self) -> None:
        with self._lock:
            guards = list(self.guards)
        for guard in guards:
            _cut(guard)


def _cut(guard: socket.socket) -> None:
    with contextlib.suppress(OSError):
        guard.shutdown(socket.SHUT_RDWR)  # ends the connection for every thread blocked on it


def _host_connection(
    tls: ssl.SSLSocket,
    window: _Window,
    peers: Peers,
    identity: ident.Identity,
    code: str,
    port: int,
    proto: int,
    remote: str,
) -> None:
    """Serve one joiner. MeshError before the confirmation: ignore this connection (no try is used). A wrong
    confirmation counts a try. PairingFailed: the code was right and the pairing ends."""
    fp_host = identity.fingerprint
    first = _expect(wire.read_header(tls), "spake")
    try:
        cert_der = base64.b64decode(first["cert"], validate=True)
        x509.load_der_x509_certificate(cert_der)
    except (KeyError, ValueError, TypeError) as e:
        raise MeshError("bad certificate") from e
    fp_join = ident.fingerprint(cert_der)

    # NOTE: spake2 is pure Python, so its running time depends on the secret (it is not constant-time). It runs
    # once per connection and a try costs a full round trip, so a timing attack has at most `max_tries` samples.
    spake = SPAKE2_A(code.encode(), idA=LABEL, idB=LABEL)
    outbound = spake.start()
    try:
        key = spake.finish(_hex(first, "msg"))
    except Exception as e:  # the library raises its own and ValueError for a malformed message
        raise MeshError("bad SPAKE2 message") from e
    wire.write_header(tls, {"t": "spake", "msg": outbound.hex()})

    theirs = _expect(wire.read_header(tls), "confirm")
    if not _same(theirs.get("mac"), _confirm(key, b"join", fp_host, fp_join)):
        window.bad_code()
        with contextlib.suppress(MeshError, OSError):
            wire.write_header(tls, {"t": "fail"})
        raise MeshError("wrong code")
    wire.write_header(tls, {"t": "confirm", "mac": _confirm(key, b"host", fp_host, fp_join)})

    with window.commit:
        if window.done.is_set():
            raise MeshError("the pairing is over")
        try:
            peer = _exchange(tls, peers, identity, port, proto, remote, cert_der, fp_join)
        except PairingFailed as e:
            window.finish(e)
            raise
        window.finish(peer)


def _exchange(
    tls,
    peers: Peers,
    identity: ident.Identity,
    port: int,
    proto: int,
    remote: str,
    cert_der: bytes,
    fp_join: str,
) -> Peer:
    """After the confirmation the joiner has proven it holds the code: what it says is authentic. The host stores
    the peer after the joiner's "ok" and then says "done"; the joiner stores only on "done". If "done" cannot be
    written the host's entry is taken back, so a dropped connection leaves neither side with a peer."""
    hello = _expect(wire.read_header(tls), "hello")
    try:
        name, their_proto, their_port = (
            check_name(hello.get("name")),
            _proto(hello.get("proto")),
            _port(hello.get("port")),
        )
    except MeshError as e:
        raise PairingFailed(f"the other machine sent a bad hello: {e}") from e
    refuse = None
    if their_proto != proto:
        refuse = _mismatch(name, their_proto, proto)
    elif peers.get(name) is not None or peers.by_fingerprint(fp_join) is not None:
        refuse = (
            f"'{name}' is already a peer of {identity.name}: pair again with --name <another name> "
            f"(or run 'dock mesh forget {name}' there first)"
        )
    wire.write_header(
        tls,
        {
            "t": "hello",
            "name": identity.name,
            "proto": proto,
            "port": port,
            **({"refuse": refuse} if refuse else {}),
        },
    )
    if refuse:
        raise PairingFailed(refuse)
    answer = wire.read_header(tls)
    if answer.get("t") != "ok":
        reason = uimsg.sanitize(str(answer.get("reason", "no reason given")))[:200]
        raise PairingFailed(f"{name} did not finish the pairing: {reason}")
    peer = Peer(
        name=name,
        fingerprint=fp_join,
        address=remote,
        port=their_port,
        proto=their_proto,
        cert_pem=_cert_pem(cert_der),
    )
    try:
        peers.add(peer)
    except MeshError as e:
        raise PairingFailed(str(e)) from e
    try:
        wire.write_header(tls, {"t": "done"})
    except (MeshError, OSError) as e:
        peers.remove(name)
        raise PairingFailed(
            f"the connection to {name} dropped before the pairing finished: nothing was stored"
        ) from e
    return peer


def _serve(
    conn: socket.socket,
    addr,
    ctx: ssl.SSLContext,
    window: _Window,
    peers: Peers,
    identity: ident.Identity,
    code: str,
    port: int,
    proto: int,
    limit: float,
) -> None:
    """One connection, in its own thread, with an absolute deadline `limit` (monotonic): a watchdog cuts the
    connection then, however slowly or steadily the other side sends (a per-read timeout alone is reset by every
    byte)."""
    guard = conn.dup()
    with window._lock:
        window.guards.add(guard)
    timer = threading.Timer(max(limit - time.monotonic(), 0), _cut, (guard,))
    timer.daemon = True
    timer.start()
    try:
        with conn:
            conn.settimeout(max(limit - time.monotonic(), 0.05))
            try:
                tls, _ = tlsctx.server_handshake(ctx, conn, None)
            except MeshError, OSError:
                return
            with tls:
                try:
                    _host_connection(tls, window, peers, identity, code, port, proto, addr[0])
                except PairingFailed:
                    pass  # recorded in the window by the commit step
                except MeshError, OSError:
                    pass  # not a code guess (those were counted): a stranger's noise or a dropped connection
    finally:
        timer.cancel()
        with window._lock:
            window.guards.discard(guard)
        guard.close()
        window.slots.release()


def host_pairing(
    store,
    identity: ident.Identity,
    *,
    port: int,
    timeout: float = 120,
    max_tries: int = 5,
    code: str | None = None,
    bind: str = "0.0.0.0",
    proto: int = wire.MESH_PROTO,
    show: Callable[[str, float], None] | None = None,
    on_listen: Callable[[int], None] | None = None,
) -> Peer:
    """Listen for one pairing and return the peer that completed it.

    `show(code, expires_at)` tells the user the code (epoch seconds); `on_listen(port)` says where we listen (port 0
    picks a free one). `bind` is the interface for the pairing window only: it closes at the first success, after
    `max_tries` wrong codes or after `timeout` seconds. MeshError when it ends without a peer.

    Every connection is served in its own thread with an absolute deadline of CONN_TIMEOUT (and never past the
    window), so one stranger cannot keep the real joiner waiting.

    NOTE: anyone on the LAN who can reach the port can burn the `max_tries` tries and so end the window: that is a
    denial of service of one pairing, not a way in (the code is still needed). The user just runs it again.
    """
    code = code or new_code()
    if not _CODE.fullmatch(code):
        raise MeshError("the code must be 6 digits")
    check_name(identity.name)  # the joiner would refuse it late, after the code was spent
    peers = Peers(store)
    ctx = tlsctx.server_ctx(identity)  # the joiner is not asked for a cert: it is not known yet
    window = _Window(max_tries)
    deadline = time.monotonic() + timeout
    with socket.create_server((bind, port)) as listener:
        bound = listener.getsockname()[1]
        if show:
            show(code, time.time() + timeout)
        if on_listen:
            on_listen(bound)
        listener.settimeout(0.1)  # also how quickly a finished window is noticed
        while not window.done.is_set() and time.monotonic() < deadline:
            try:
                conn, addr = listener.accept()
            except TimeoutError:
                continue
            if not window.slots.acquire(blocking=False):
                conn.close()  # too many at once: a stranger flooding, not the one joiner
                continue
            limit = min(time.monotonic() + CONN_TIMEOUT, deadline)
            threading.Thread(
                target=_serve,
                daemon=True,
                args=(conn, addr, ctx, window, peers, identity, code, bound, proto, limit),
            ).start()
        listener.close()
        with (
            window.commit
        ):  # a joiner that is mid-way finishes (its deadline is within the window) or fails first
            pass
        window.cancel_all()
    if isinstance(window.outcome, Peer):
        return window.outcome
    if window.outcome is not None:
        raise window.outcome
    if window.exhausted:
        raise MeshError(f"pairing ended: {window.tries} wrong codes were tried")
    raise MeshError("pairing expired: no machine paired in time")


# --- joiner ----------------------------------------------------------------------------------------------------
def join(
    store,
    identity: ident.Identity,
    code: str,
    address: str,
    port: int,
    name: str | None = None,
    *,
    proto: int = wire.MESH_PROTO,
    timeout: float = CONN_TIMEOUT,
) -> Peer:
    """Pair with the host at address:port using its code; returns the stored peer (the host). MeshError on any
    refusal, OSError when the host cannot be reached."""
    if not _CODE.fullmatch(code):
        raise MeshError("the code is 6 digits, as shown by 'dock mesh pair' on the other machine")
    my_name = check_name(name or identity.name)
    peers = Peers(store)
    with socket.create_connection((address, port), timeout) as sock:
        sock.settimeout(timeout)
        tls, fp_host = tlsctx.client_handshake(
            tlsctx.client_ctx(identity), sock, None
        )  # pinned below, by the MAC
        with tls:
            cert_der = ssl.PEM_cert_to_DER_cert(identity.cert_pem.decode())
            spake = SPAKE2_B(code.encode(), idA=LABEL, idB=LABEL)
            wire.write_header(
                tls, {"t": "spake", "msg": spake.start().hex(), "cert": base64.b64encode(cert_der).decode()}
            )
            reply = _expect(wire.read_header(tls), "spake")
            try:
                key = spake.finish(_hex(reply, "msg"))
            except Exception as e:
                raise MeshError("the other machine sent a bad SPAKE2 message") from e
            wire.write_header(
                tls, {"t": "confirm", "mac": _confirm(key, b"join", fp_host, identity.fingerprint)}
            )
            answer = wire.read_header(tls)
            if answer.get("t") == "fail":
                raise MeshError(
                    "wrong code (or something is intercepting the connection): check the code and try again"
                )
            if not _same(
                _expect(answer, "confirm").get("mac"), _confirm(key, b"host", fp_host, identity.fingerprint)
            ):
                raise MeshError("the other machine did not prove it knows the code: pairing refused")

            # TODO(mesh phase 2): the joiner serves nothing yet, so the port it announces is DEFAULT_PORT until it has its own.
            wire.write_header(tls, {"t": "hello", "name": my_name, "proto": proto, "port": wire.DEFAULT_PORT})
            hello = _expect(wire.read_header(tls), "hello")
            host_name, host_proto = check_name(hello.get("name")), _proto(hello.get("proto"))
            problem = None
            if host_proto != proto:
                problem = _mismatch(host_name, host_proto, proto)
            elif isinstance(hello.get("refuse"), str):
                raise MeshError(f"{host_name} refused: {uimsg.sanitize(hello['refuse'])[:300]}")
            elif peers.get(host_name) is not None or peers.by_fingerprint(fp_host) is not None:
                problem = (
                    f"this machine already has a peer called '{host_name}' or this host already paired: "
                    f"run 'dock mesh forget {host_name}' first"
                )
            if problem:
                wire.write_header(tls, {"t": "error", "reason": problem})
                raise MeshError(problem)
            peer = Peer(
                name=host_name,
                fingerprint=fp_host,
                address=address,
                port=port,
                proto=host_proto,
                cert_pem=_cert_pem(tls.getpeercert(binary_form=True)),
            )
            wire.write_header(tls, {"t": "ok"})
            _expect(wire.read_header(tls), "done")  # the host has stored us: only now do we store it
            peers.add(peer)
            return peer
