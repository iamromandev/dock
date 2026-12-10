"""TLS 1.3 for the mesh, with self-signed certs known by their fingerprint.

SECURITY: the certs are self-signed, so no CA can vouch for them and the ssl layer cannot verify them. The contexts
therefore use CERT_NONE (client side) or CERT_OPTIONAL (server side), which turns the ssl layer's check off; the
real check is the PIN: the SHA-256 fingerprint of the peer's cert, compared to the one learned while pairing.
Never connect with these contexts without pinning. `client_handshake` and `server_handshake` do the handshake
and the pin as one step so a caller cannot forget it; they are the only way this package wraps a socket.

The pin is skipped only when `expected` is None, which pairing uses: there the fingerprint is not known yet and
is authenticated by the SPAKE2 confirmation instead (see pair.py).
"""

from __future__ import annotations

import hmac
import socket
import ssl

from hostkit.mesh import identity as ident
from hostkit.mesh.wire import MeshError

REFUSAL_WAIT = 0.3  # seconds `probe` listens for a refusal after the handshake
SNI = "dock-mesh"  # the name is never checked; the pin is


def _base(purpose: ssl.Purpose, identity: ident.Identity) -> ssl.SSLContext:
    ctx = ssl.SSLContext(
        ssl.PROTOCOL_TLS_SERVER if purpose == ssl.Purpose.CLIENT_AUTH else ssl.PROTOCOL_TLS_CLIENT
    )
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(identity.cert_path, identity.key_path)
    return ctx


def server_ctx(identity: ident.Identity, trusted_pems: list[str] | None = None) -> ssl.SSLContext:
    """A server context.

    trusted_pems None: the client is not asked for a cert (pairing: the joiner is not known yet).
    trusted_pems given: the client is asked for one; OpenSSL only accepts a cert that is one of these (a
    self-signed cert has to be its own anchor), then `server_handshake` pins its fingerprint as well.
    """
    ctx = _base(ssl.Purpose.CLIENT_AUTH, identity)
    if trusted_pems is not None:
        ctx.verify_mode = ssl.CERT_OPTIONAL  # see the module note: the pin is the real check
        for pem in trusted_pems:
            ctx.load_verify_locations(cadata=pem)
    return ctx


def client_ctx(identity: ident.Identity) -> ssl.SSLContext:
    ctx = _base(ssl.Purpose.SERVER_AUTH, identity)
    ctx.check_hostname = False  # self-signed: see the module note
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def peer_fp(sslobj) -> str | None:
    """The fingerprint of the cert the peer presented in this handshake, or None if it presented none."""
    der = sslobj.getpeercert(binary_form=True)
    return ident.fingerprint(der) if der else None


def verify_pinned(sslobj, expected: str | set[str] | frozenset[str]) -> str:
    """The peer's fingerprint if it is `expected` (one value or a set); MeshError otherwise."""
    allowed = {expected} if isinstance(expected, str) else set(expected)
    got = peer_fp(sslobj)
    if got is None:
        raise MeshError("the peer presented no certificate")
    if not any(hmac.compare_digest(got, want) for want in allowed):
        raise MeshError(f"the peer's fingerprint {got} is not a trusted one")
    return got


def _wrap(ctx: ssl.SSLContext, sock, expected, **kw):
    try:
        tls = ctx.wrap_socket(sock, **kw)
    except ssl.SSLError as e:
        raise MeshError(f"TLS handshake failed: {e.reason or e}") from e
    try:
        fp = peer_fp(tls) if expected is None else verify_pinned(tls, expected)
    except BaseException:
        tls.close()
        raise
    return tls, fp


def client_handshake(ctx: ssl.SSLContext, sock, expected: str | set[str] | None):
    """TLS handshake as the client, then the pin. Returns (tls socket, the server's fingerprint).

    `expected` is required: a fingerprint (or set) to pin, or None only while pairing.
    """
    return _wrap(ctx, sock, expected, server_hostname=SNI)


def server_handshake(ctx: ssl.SSLContext, sock, expected: str | set[str] | None):
    """TLS handshake as the server, then the pin of the client's cert. Returns (tls socket, the client's
    fingerprint or None when it was not asked for one). `expected` as in `client_handshake`."""
    return _wrap(ctx, sock, expected, server_side=True)


def probe(identity: ident.Identity, address: str, port: int, expected: str, timeout: float = 1.0) -> bool:
    """Whether address:port is a host with cert `expected` that accepts our cert, within about `timeout` seconds.

    In TLS 1.3 the client finishes its handshake before the server has looked at the client cert, so a refusal only
    shows on the first read: an alert or a reset means offline, data or a quiet connection means online."""
    try:
        with socket.create_connection((address, port), timeout) as sock:
            sock.settimeout(timeout)
            tls, _ = client_handshake(client_ctx(identity), sock, expected)
            with tls:
                tls.settimeout(min(timeout, REFUSAL_WAIT))
                try:
                    tls.recv(1)
                except TimeoutError:
                    pass  # an accepting server that waits for us to speak
            return True
    except MeshError, OSError:  # ssl.SSLError is an OSError
        return False
