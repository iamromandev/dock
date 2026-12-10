"""TLS with self-signed certs: the handshake and the fingerprint pin are one step, over a real loopback pair."""

import socket
import threading

import pytest
from hostkit.mesh import tlsctx
from hostkit.mesh.wire import MeshError


def _serve(ctx, expected, out):
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()

    def run():
        conn, _ = listener.accept()
        try:
            tls, fp = tlsctx.server_handshake(ctx, conn, expected)
            out.append(fp)
            tls.sendall(b"k")
            tls.close()
        except (MeshError, OSError) as e:
            out.append(e)
            conn.close()
        finally:
            listener.close()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return listener.getsockname(), t


def _connect(identity, addr, expected):
    sock = socket.create_connection(addr, 5)
    try:
        return tlsctx.client_handshake(tlsctx.client_ctx(identity), sock, expected)
    except BaseException:
        sock.close()
        raise


def test_the_client_accepts_the_server_it_pinned(make_machine):
    # bug: a pin check that compares the wrong value rejects the right peer
    _, server_id = make_machine("srv")
    _, client_id = make_machine("cli")
    out = []
    addr, t = _serve(tlsctx.server_ctx(server_id), None, out)
    tls, fp = _connect(client_id, addr, server_id.fingerprint)
    assert fp == server_id.fingerprint and tls.recv(1) == b"k"
    tls.close()
    t.join(5)


def test_the_client_refuses_a_server_with_another_fingerprint(make_machine):
    # bug: CERT_NONE without a pin trusts anyone on the network
    _, server_id = make_machine("srv")
    _, client_id = make_machine("cli")
    _, other = make_machine("other")
    addr, t = _serve(tlsctx.server_ctx(server_id), None, [])
    with pytest.raises(MeshError, match="fingerprint"):
        _connect(client_id, addr, other.fingerprint)
    t.join(5)


def test_a_set_of_fingerprints_pins_any_member(make_machine):
    # bug: a set compared as a string never matches
    _, server_id = make_machine("srv")
    _, client_id = make_machine("cli")
    addr, t = _serve(tlsctx.server_ctx(server_id), None, [])
    _, fp = _connect(client_id, addr, {"SHA256:nope", server_id.fingerprint})
    assert fp == server_id.fingerprint
    t.join(5)


def test_the_server_pins_a_client_whose_cert_it_trusts(make_machine):
    # bug: a server that never asks for the client cert cannot tell which peer called
    _, server_id = make_machine("srv")
    _, client_id = make_machine("cli")
    out = []
    ctx = tlsctx.server_ctx(server_id, trusted_pems=[client_id.cert_pem.decode()])
    addr, t = _serve(ctx, {client_id.fingerprint}, out)
    tls, _ = _connect(client_id, addr, server_id.fingerprint)
    assert tls.recv(1) == b"k"
    t.join(5)
    assert out == [client_id.fingerprint]


def test_the_server_refuses_a_client_that_is_not_pinned(make_machine):
    # bug: any client with a cert is let in when the pin set is not checked
    _, server_id = make_machine("srv")
    _, client_id = make_machine("cli")
    _, other = make_machine("other")
    ctx = tlsctx.server_ctx(server_id, trusted_pems=[client_id.cert_pem.decode()])
    out = []
    addr, t = _serve(ctx, {other.fingerprint}, out)
    try:
        tls, _ = _connect(client_id, addr, server_id.fingerprint)
        assert tls.recv(1) != b"k"  # TLS 1.3: the client only learns of the refusal on its first read
    except OSError:
        pass
    t.join(5)
    assert isinstance(out[0], MeshError)


def test_tls_older_than_1_3_is_refused(make_machine):
    # bug: allowing TLS 1.2 weakens the pinned channel
    import ssl

    _, server_id = make_machine("srv")
    assert tlsctx.server_ctx(server_id).minimum_version == ssl.TLSVersion.TLSv1_3
    assert tlsctx.client_ctx(server_id).minimum_version == ssl.TLSVersion.TLSv1_3


def test_probe_is_true_only_for_a_listener_with_the_pinned_cert(make_machine):
    # bug: "online" shown for any open port, or for a host whose cert is not the pinned one
    _, server_id = make_machine("srv")
    _, client_id = make_machine("cli")
    addr, t = _serve(tlsctx.server_ctx(server_id), None, [])
    assert tlsctx.probe(client_id, addr[0], addr[1], server_id.fingerprint, timeout=1) is True
    t.join(5)
    addr, t = _serve(tlsctx.server_ctx(server_id), None, [])
    assert tlsctx.probe(client_id, addr[0], addr[1], "SHA256:other", timeout=1) is False
    t.join(5)
    assert (
        tlsctx.probe(client_id, addr[0], addr[1], server_id.fingerprint, timeout=1) is False
    )  # nothing listens now


def test_probe_is_false_for_a_server_that_does_not_trust_our_cert(make_machine):
    # bug: in TLS 1.3 the client finishes first, so a handshake that returned is not proof the server accepted us
    _, server_id = make_machine("srv")
    _, client_id = make_machine("cli")
    _, other = make_machine("other")
    ctx = tlsctx.server_ctx(server_id, trusted_pems=[other.cert_pem.decode()])
    addr, t = _serve(ctx, {other.fingerprint}, [])
    assert tlsctx.probe(client_id, addr[0], addr[1], server_id.fingerprint, timeout=1) is False
    t.join(5)


def test_probe_is_true_for_a_server_that_accepts_us_and_then_waits(make_machine):
    # bug: treating the silence of an accepting server (it waits for a request) as a failure
    _, server_id = make_machine("srv")
    _, client_id = make_machine("cli")
    ctx = tlsctx.server_ctx(server_id, trusted_pems=[client_id.cert_pem.decode()])
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    held = []

    def run():
        conn, _ = listener.accept()
        held.append(tlsctx.server_handshake(ctx, conn, {client_id.fingerprint})[0])

    t = threading.Thread(target=run, daemon=True)
    t.start()
    host, port = listener.getsockname()
    assert tlsctx.probe(client_id, host, port, server_id.fingerprint, timeout=1) is True
    t.join(5)
    listener.close()
