"""Pairing in one process on loopback: a host and a joiner, each with its own store."""

import base64
import socket
import ssl
import struct
import threading
import time

import pytest
from hostkit.mesh import pair, tlsctx, wire
from hostkit.mesh.peers import Peers
from hostkit.mesh.wire import MeshError
from spake2 import SPAKE2_B

CODE = "492817"


class Host:
    """host_pairing in a thread; `.port` is where it listens, `.result()` its Peer or the error it raised."""

    def __init__(self, store, identity, **kw):
        self.shown = []
        self._ready = threading.Event()
        self._out = []
        self.port = 0
        kw.setdefault("code", CODE)
        kw.setdefault("timeout", 20)

        def listening(port):
            self.port = port
            self._ready.set()

        def run():
            try:
                self._out.append(
                    pair.host_pairing(
                        store,
                        identity,
                        port=0,
                        bind="127.0.0.1",
                        show=lambda c, exp: self.shown.append((c, exp)),
                        on_listen=listening,
                        **kw,
                    )
                )
            except BaseException as e:
                self._out.append(e)
            finally:
                self._ready.set()

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        assert self._ready.wait(5)

    def result(self):
        self.thread.join(10)
        assert not self.thread.is_alive()
        if isinstance(self._out[0], BaseException):
            raise self._out[0]
        return self._out[0]


def test_pairing_stores_each_machine_on_the_other(make_machine):
    # bug: storing a fingerprint that is not the one from the cert actually used would pin the wrong peer
    (hs, hid), (js, jid) = make_machine("hostbox"), make_machine("joinbox")
    host = Host(hs, hid)
    got = pair.join(js, jid, CODE, "127.0.0.1", host.port)
    on_host = host.result()
    assert (got.name, got.fingerprint, got.port) == ("hostbox", hid.fingerprint, host.port)
    assert (on_host.name, on_host.fingerprint) == ("joinbox", jid.fingerprint)
    assert Peers(js).get("hostbox") == got and Peers(hs).get("joinbox") == on_host
    assert on_host.address == "127.0.0.1" and on_host.proto == got.proto == wire.MESH_PROTO
    assert host.shown and host.shown[0][0] == CODE


def test_a_wrong_code_is_refused_and_the_right_one_still_works(make_machine):
    # bug: a mismatched code accepted, or one bad try ending the pairing for the real user
    (hs, hid), (js, jid) = make_machine("hostbox"), make_machine("joinbox")
    host = Host(hs, hid)
    with pytest.raises(MeshError, match="code"):
        pair.join(js, jid, "000000", "127.0.0.1", host.port)
    assert Peers(js).list() == [] and Peers(hs).list() == []
    pair.join(js, jid, CODE, "127.0.0.1", host.port)
    assert host.result().name == "joinbox"


def test_five_wrong_codes_end_the_pairing(make_machine):
    # bug: no limit lets an attacker on the LAN try all million codes
    (hs, hid), (js, jid) = make_machine("hostbox"), make_machine("joinbox")
    host = Host(hs, hid)
    for _ in range(5):
        with pytest.raises(MeshError):
            pair.join(js, jid, "000000", "127.0.0.1", host.port)
    with pytest.raises(MeshError, match="wrong codes"):
        host.result()
    with pytest.raises(OSError):  # nothing listens any more, so the right code is of no use either
        pair.join(js, jid, CODE, "127.0.0.1", host.port)
    assert Peers(hs).list() == []


def test_the_pairing_expires(make_machine):
    # bug: a code that stays valid until the process ends
    hs, hid = make_machine("hostbox")
    host = Host(hs, hid, timeout=0.3)
    with pytest.raises(MeshError, match="expired"):
        host.result()


def test_a_code_works_once(make_machine):
    # bug: a listener that keeps running after success lets a second machine use the same code
    (hs, hid), (js, jid) = make_machine("hostbox"), make_machine("joinbox")
    third_store, third = make_machine("third")
    host = Host(hs, hid)
    pair.join(js, jid, CODE, "127.0.0.1", host.port)
    host.result()
    with pytest.raises(OSError):
        pair.join(third_store, third, CODE, "127.0.0.1", host.port)
    assert Peers(hs).get("third") is None


def test_the_code_never_crosses_the_wire(make_machine, monkeypatch):
    # bug: sending the code (or a hash of it) in a header would let a listener on the path learn it
    sent = []
    real = wire.write_header
    monkeypatch.setattr(wire, "write_header", lambda sock, obj: (sent.append(repr(obj)), real(sock, obj))[1])
    (hs, hid), (js, jid) = make_machine("hostbox"), make_machine("joinbox")
    host = Host(hs, hid)
    pair.join(js, jid, CODE, "127.0.0.1", host.port)
    host.result()
    assert len(sent) >= 6 and not any(CODE in s for s in sent)


def test_a_different_protocol_number_is_refused_on_both_sides(make_machine):
    # bug: pairing two machines that cannot talk, to find out later
    (hs, hid), (js, jid) = make_machine("hostbox"), make_machine("joinbox")
    host = Host(hs, hid, proto=2)
    with pytest.raises(MeshError, match="hostbox runs mesh protocol 2, this machine 1: update dock"):
        pair.join(js, jid, CODE, "127.0.0.1", host.port)
    with pytest.raises(MeshError, match="joinbox runs mesh protocol 1, this machine 2: update dock"):
        host.result()
    assert Peers(js).list() == [] and Peers(hs).list() == []


def test_a_name_the_host_already_has_asks_for_name(make_machine):
    # bug: the second "laptop" silently replaces the first, or fails with no way out
    (hs, hid), (js, jid) = make_machine("hostbox"), make_machine("joinbox")
    other_store, other = make_machine("joinbox", home="joinbox-old")
    host = Host(hs, hid, code=CODE)
    pair.join(other_store, other, CODE, "127.0.0.1", host.port)
    host.result()
    host2 = Host(hs, hid, code="111111")
    with pytest.raises(MeshError, match="--name"):
        pair.join(js, jid, "111111", "127.0.0.1", host2.port)
    with pytest.raises(MeshError, match="--name"):
        host2.result()
    assert Peers(js).list() == []
    host3 = Host(hs, hid, code="222222")
    assert pair.join(js, jid, "222222", "127.0.0.1", host3.port, name="joinbox2").name == "hostbox"
    assert host3.result().name == "joinbox2"


def test_a_host_name_the_joiner_already_has_is_refused_before_anything_is_stored(make_machine):
    # bug: two peers of one name on the joiner make `forget` ambiguous
    (hs, hid), (js, jid) = make_machine("hostbox"), make_machine("joinbox")
    old_store, old = make_machine("hostbox", home="hostbox-old")
    first = Host(old_store, old)
    pair.join(js, jid, CODE, "127.0.0.1", first.port)
    first.result()
    host = Host(hs, hid, code="333333")
    with pytest.raises(MeshError, match="forget"):
        pair.join(js, jid, "333333", "127.0.0.1", host.port)
    with pytest.raises(MeshError):
        host.result()
    assert Peers(hs).list() == []


def test_a_malformed_code_is_refused_without_connecting(make_machine):
    # bug: a code that is not 6 digits would be sent through SPAKE2 for nothing
    js, jid = make_machine("joinbox")
    for bad in ("12345", "abcdef", "1234567"):
        with pytest.raises(MeshError, match="6 digits"):
            pair.join(js, jid, bad, "127.0.0.1", 1)


def test_a_relay_with_its_own_cert_cannot_pair_even_with_the_right_code(make_machine):
    # bug: confirming only the code (not the TLS certs) lets a man in the middle relay SPAKE2 and pair both ends with itself
    (hs, hid), (js, jid), (_, mid) = make_machine("hostbox"), make_machine("joinbox"), make_machine("mitm")
    host = Host(hs, hid, max_tries=1)
    relay = socket.create_server(("127.0.0.1", 0))

    def run():
        down, _ = relay.accept()
        up_sock = socket.create_connection(("127.0.0.1", host.port), 5)
        joiner_side, _ = tlsctx.server_handshake(tlsctx.server_ctx(mid), down, None)
        host_side, _ = tlsctx.client_handshake(tlsctx.client_ctx(mid), up_sock, None)
        try:
            for src, dst in [
                (joiner_side, host_side),
                (host_side, joiner_side),
                (joiner_side, host_side),
                (host_side, joiner_side),
            ]:
                wire.write_header(dst, wire.read_header(src))
        except MeshError, OSError:
            pass
        finally:
            joiner_side.close()
            host_side.close()

    threading.Thread(target=run, daemon=True).start()
    with pytest.raises(MeshError, match="intercepting"):  # the host's fail frame, relayed
        pair.join(js, jid, CODE, "127.0.0.1", relay.getsockname()[1])
    relay.close()
    with pytest.raises(MeshError, match="wrong codes"):
        host.result()
    assert Peers(js).list() == [] and Peers(hs).list() == []


def _tls(port, identity):
    sock = socket.create_connection(("127.0.0.1", port), 5)
    return tlsctx.client_handshake(tlsctx.client_ctx(identity), sock, None)


def _raw_join(port, identity, code, last):
    """The joiner's side by hand up to and including the hello exchange, then `last(tls)`."""
    tls, fp_host = _tls(port, identity)
    with tls:
        cert_der = ssl.PEM_cert_to_DER_cert(identity.cert_pem.decode())
        spake = SPAKE2_B(code.encode(), idA=pair.LABEL, idB=pair.LABEL)
        wire.write_header(
            tls, {"t": "spake", "msg": spake.start().hex(), "cert": base64.b64encode(cert_der).decode()}
        )
        key = spake.finish(bytes.fromhex(wire.read_header(tls)["msg"]))
        wire.write_header(
            tls, {"t": "confirm", "mac": pair._confirm(key, b"join", fp_host, identity.fingerprint)}
        )
        wire.read_header(tls)
        wire.write_header(
            tls, {"t": "hello", "name": "rawbox", "proto": wire.MESH_PROTO, "port": wire.DEFAULT_PORT}
        )
        wire.read_header(tls)
        last(tls)


def _dribble(port, identity, stop):
    """A stranger that finishes the TLS handshake, announces a large frame and then sends it one byte at a time."""
    try:
        tls, _ = _tls(port, identity)
        with tls:
            tls.sendall(b"\x0f\xa0")
            while not stop.is_set():
                tls.sendall(b"\x00")
                time.sleep(0.1)
    except MeshError, OSError:
        pass


@pytest.fixture
def dribbler():
    stop = threading.Event()
    started = []

    def start(port, identity):
        t = threading.Thread(target=_dribble, args=(port, identity, stop), daemon=True)
        t.start()
        started.append(t)

    yield start
    stop.set()
    for t in started:
        t.join(2)


def test_a_dribbling_stranger_cannot_hold_the_window_open(make_machine, monkeypatch, dribbler):
    # bug: per-read timeouts that every byte resets let one slow client hold the host far past its window
    monkeypatch.setattr(pair, "CONN_TIMEOUT", 0.5)
    (hs, hid), (_, sid) = make_machine("hostbox"), make_machine("stranger")
    host = Host(hs, hid, timeout=1.5)
    dribbler(host.port, sid)
    started = time.monotonic()
    with pytest.raises(MeshError, match="expired"):
        host.result()
    assert time.monotonic() - started < 4


def test_the_real_joiner_pairs_while_a_stranger_dribbles(make_machine, monkeypatch, dribbler):
    # bug: one connection at a time lets a stranger block the real joiner
    monkeypatch.setattr(pair, "CONN_TIMEOUT", 2.0)
    (hs, hid), (js, jid), (_, sid) = (
        make_machine("hostbox"),
        make_machine("joinbox"),
        make_machine("stranger"),
    )
    host = Host(hs, hid, timeout=10)
    dribbler(host.port, sid)
    pair.join(js, jid, CODE, "127.0.0.1", host.port)
    assert host.result().name == "joinbox"


def _garbage(tls):
    tls.sendall(b"\x00\x04nope")


def _wrong_frame(tls):
    wire.write_header(tls, {"t": "hello"})


def _oversized(tls):
    tls.sendall(struct.pack(">H", wire.MAX_HEADER + 1))


@pytest.mark.parametrize(
    "noise",
    [_garbage, _wrong_frame, _oversized, lambda tls: None],
    ids=["garbage", "wrong-frame", "oversized-frame", "early-close"],
)
def test_a_strangers_noise_costs_no_try_and_the_real_joiner_still_pairs(make_machine, noise):
    # bug: noise counted as a wrong code (one stranger ends the pairing), or an error that stops the host
    (hs, hid), (js, jid), (_, sid) = (
        make_machine("hostbox"),
        make_machine("joinbox"),
        make_machine("stranger"),
    )
    host = Host(hs, hid, max_tries=1)
    tls, _ = _tls(host.port, sid)
    noise(tls)
    tls.close()
    pair.join(js, jid, CODE, "127.0.0.1", host.port)
    assert host.result().name == "joinbox"


def test_a_try_is_counted_even_when_the_fail_reply_cannot_be_written(make_machine, monkeypatch):
    # bug: counting after the write lets a client that resets right after its confirm guess without limit
    real = wire.write_header

    def flaky(sock, obj):
        if obj.get("t") == "fail":
            raise OSError("connection reset")
        real(sock, obj)

    monkeypatch.setattr(wire, "write_header", flaky)
    (hs, hid), (js, jid) = make_machine("hostbox"), make_machine("joinbox")
    host = Host(hs, hid, max_tries=1)
    with pytest.raises((MeshError, OSError)):
        pair.join(js, jid, "000000", "127.0.0.1", host.port)
    with pytest.raises(MeshError, match="wrong codes"):
        host.result()


def test_a_host_that_cannot_send_done_keeps_no_peer_and_neither_does_the_joiner(make_machine, monkeypatch):
    # bug: one side stores the peer while the other never learns the pairing finished
    real = wire.write_header

    def flaky(sock, obj):
        if obj.get("t") == "done":
            raise OSError("connection reset")
        real(sock, obj)

    monkeypatch.setattr(wire, "write_header", flaky)
    (hs, hid), (js, jid) = make_machine("hostbox"), make_machine("joinbox")
    host = Host(hs, hid)
    with pytest.raises((MeshError, OSError)):
        pair.join(js, jid, CODE, "127.0.0.1", host.port)
    with pytest.raises(pair.PairingFailed):
        host.result()
    assert Peers(js).list() == [] and Peers(hs).list() == []


def test_a_joiner_that_drops_after_hello_leaves_no_peer_on_the_host(make_machine):
    # bug: the host storing the peer before the joiner confirmed it
    (hs, hid), (js, jid), (_, rid) = make_machine("hostbox"), make_machine("joinbox"), make_machine("rawbox")
    host = Host(hs, hid)
    _raw_join(host.port, rid, CODE, lambda tls: None)
    assert Peers(hs).list() == []
    pair.join(js, jid, CODE, "127.0.0.1", host.port)
    assert host.result().name == "joinbox"


def test_the_joiners_reason_is_sanitised_before_it_reaches_the_user(make_machine):
    # bug: a remote string with an escape sequence is printed raw
    (hs, hid), (_, rid) = make_machine("hostbox"), make_machine("rawbox")
    host = Host(hs, hid)
    _raw_join(
        host.port, rid, CODE, lambda tls: wire.write_header(tls, {"t": "error", "reason": "bad\x1b[2Jtext"})
    )
    with pytest.raises(MeshError) as caught:
        host.result()
    assert "\x1b" not in str(caught.value) and "bad" in str(caught.value)


def test_a_machine_name_that_is_not_usable_is_refused_before_listening(make_machine):
    # bug: an identity whose name the peer cannot accept makes every pairing fail late
    import dataclasses

    hs, hid = make_machine("hostbox")
    with pytest.raises(MeshError, match="machine name"):
        pair.host_pairing(
            hs, dataclasses.replace(hid, name="x" * 100), port=0, bind="127.0.0.1", code=CODE, timeout=1
        )
