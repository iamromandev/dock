"""Choosing a peer for an automatic route: ranking, consent without a terminal, reasons, and the time it may take."""

import socket
import struct
import threading
import time
from pathlib import Path

import pytest
from hostkit.mesh import forward, tlsctx
from hostkit.mesh import identity as ident
from hostkit.mesh.forward import Candidate, Info
from hostkit.mesh.peers import Peer, Peers
from hostkit.mesh.routes import Routes
from hostkit.mesh.wire import MeshError


def pair(store, *names):
    for n in names:
        Peers(store).add(Peer(name=n, fingerprint=f"fp-{n}", address="127.0.0.1", port=1, proto=1))


def info(kind="cuda", mem=1000, sessions=0, running=True, server="lipsync"):
    return Info(
        gpu_kind=kind,
        gpu_name=None,
        gpu_mb=None,
        mem_total=None,
        mem_avail=mem,
        cpus=None,
        os=None,
        arch=None,
        dock=None,
        servers={server: (running, sessions)},
    )


def answers(table, delay=None):
    """An `info` callable: peer name -> (Info | None, shared servers | None, rtt)."""

    def ask(_me, peer):
        if delay and peer.name in delay:
            delay[peer.name].wait(10)
        return table[peer.name]

    return ask


class Approver:
    def __init__(self, decision="refused", no=()):
        self.decision, self.no, self.asked = decision, no, []

    def route(self, plugin_id, server, peer):
        self.asked.append(peer)
        return "no" if peer in self.no else self.decision


def test_rank_puts_idle_first_then_gpu_then_memory_then_rtt_then_name_and_old_peers_last():
    # bug: one key out of order (busy cuda beats idle mps, old dock beats a none-gpu one, a tie is not broken)
    def cand(name, i, rtt=0.1):
        return Candidate(Peer(name, f"fp-{name}", "h", 1, 1), i, rtt)

    cands = [
        cand("busy", info("cuda", 9000, sessions=2)),
        cand("old", None, 0.01),
        cand("none", info("none", 9000)),
        cand("mps", info("mps", 9000)),
        cand("small", info("cuda", 100)),
        cand("big", info("cuda", 0 + 5000)),
        cand("zero", info("cuda", 0)),
        cand("slow", info("cuda", 5000), 0.5),
        cand("a-tie", info("cuda", 5000)),
        cand("stopped", info("none", 1, running=False)),
    ]
    order = [c.peer.name for c in forward.rank(cands, "lipsync")]
    assert order == ["a-tie", "big", "slow", "small", "zero", "mps", "none", "stopped", "busy", "old"]


def test_choose_picks_the_idle_cuda_peer_with_most_memory_and_says_why(store):
    # bug: a busy or weaker peer is picked, or the notice does not name the peer and the reason
    pair(store, "A", "B", "C", "D")
    table = {
        "A": (info("cuda", 99999, sessions=1), ["lipsync"], 0.1),
        "B": (info("mps", 50000), ["lipsync"], 0.1),
        "C": (info("cuda", 8000), ["lipsync"], 0.1),
        "D": (info("cuda", 16000), ["lipsync"], 0.1),
    }
    peer, why = forward.choose(store, None, "lipsync", None, info=answers(table))
    assert peer.name == "D" and why == "lipsync: on D (auto: cuda, idle)"
    table["D"] = (None, None, 0.1)  # D goes offline: the next best is C
    assert forward.choose(store, None, "lipsync", None, info=answers(table))[0].name == "C"


def test_a_peer_that_answers_info_beats_an_older_idle_one(store):
    # bug: an old dock (no info) ranks above a peer known to have no gpu, or is dropped
    pair(store, "old", "plain")
    table = {"old": (None, ["lipsync"], 0.01), "plain": (info("none", 10), ["lipsync"], 0.5)}
    assert forward.choose(store, None, "lipsync", None, info=answers(table))[0].name == "plain"
    table["plain"] = (None, ["other"], 0.5)
    peer, why = forward.choose(store, None, "lipsync", None, info=answers(table))
    assert peer.name == "old" and "details unknown" in why


def test_without_a_terminal_the_best_peer_that_is_already_allowed_is_used_and_the_skipped_one_named(store):
    # bug: the run fails although a second peer is allowed, or the better peer is skipped silently
    pair(store, "best", "second")
    table = {"best": (info("cuda", 9), ["lipsync"], 0.1), "second": (info("none", 1), ["lipsync"], 0.1)}
    Routes(store).allow("p", "second", "lipsync", "fp-second")
    approver = Approver("refused")
    peer, why = forward.choose(store, "p", "lipsync", approver, info=answers(table))
    assert peer.name == "second" and "skipped best" in why and "terminal" in why
    assert Routes(store).consented("p", "best", "lipsync", "fp-best") is False


def test_with_a_terminal_a_no_moves_to_the_next_peer_and_a_yes_is_kept(store):
    # bug: a "no" fails the whole run, or a "yes" is not stored (asked again next run)
    pair(store, "best", "second")
    table = {"best": (info("cuda", 9), ["lipsync"], 0.1), "second": (info("none", 1), ["lipsync"], 0.1)}
    approver = Approver("yes", no=("best",))
    peer, _ = forward.choose(store, "p", "lipsync", approver, info=answers(table))
    assert peer.name == "second" and approver.asked == ["best", "second"]
    assert Routes(store).consented("p", "second", "lipsync", "fp-second")
    assert not Routes(store).consented("p", "best", "lipsync", "fp-best")


def test_when_no_peer_is_usable_the_error_names_each_peer_and_the_reason(store):
    # bug: a vague failure, or a silent fallback to this machine
    pair(store, "off", "other", "new")
    table = {
        "off": (None, None, 0.1),
        "other": (info("cuda", server="image"), ["image"], 0.1),
        "new": (info("cuda"), ["lipsync"], 0.1),
    }
    with pytest.raises(MeshError) as e:
        forward.choose(store, "p", "lipsync", Approver("refused"), info=answers(table))
    text = str(e.value)
    assert "off" in text and "unreachable" in text
    assert "other" in text and "isn't sharing lipsync" in text
    assert "new" in text and "terminal" in text and "never" in text
    with pytest.raises(MeshError, match="no machines paired"):
        forward.choose(type(store)(Path(store.home) / "empty", notice=lambda _m: None), "p", "x", None)


def test_a_peer_that_hangs_costs_at_most_the_probe_time_and_is_reported(store, monkeypatch):
    # bug: choosing waits for the slowest peer one after the other (or forever)
    monkeypatch.setattr(forward, "PROBE_SECONDS", 0.3)
    pair(store, "fast", "stuck1", "stuck2")
    release = threading.Event()
    table = {
        "fast": (info(), ["lipsync"], 0.1),
        "stuck1": (info(), ["lipsync"], 0.1),
        "stuck2": (info(), ["lipsync"], 0.1),
    }
    ask = answers(table, delay={"stuck1": release, "stuck2": release})
    start = time.monotonic()
    try:
        peer, _ = forward.choose(store, None, "lipsync", None, info=ask)
        elapsed = time.monotonic() - start
        assert peer.name == "fast" and elapsed < 0.3 + 0.5 + 0.1
        with pytest.raises(MeshError, match=r"stuck1: did not answer"):
            forward.choose(
                store,
                None,
                "lipsync",
                None,
                info=answers(
                    {**table, "fast": (None, None, 0)}, delay={"stuck1": release, "stuck2": release}
                ),
            )
    finally:
        release.set()


def test_peer_info_reads_info_falls_back_to_list_for_an_old_gateway_and_none_when_unreachable(
    store, monkeypatch
):
    # bug: an old gateway's "unknown op" marks the peer offline; garbage in the reply crashes the choice
    peer = Peer("amy", "fp", "127.0.0.1", 1, 1)
    me = ident.load_or_create(store)
    replies = {
        "info": {
            "ok": True,
            "gpu": {"kind": "mps", "name": "M3", "memory_mb": 24000},
            "memory_mb": {"total": 24000, "available": "lots"},
            "cpus": 8,
            "servers": {"lipsync": {"running": True, "sessions": 2}, "bad": 5},
        },
        "list": {"ok": True, "servers": ["lipsync", 7]},
    }

    def ask(_me, _peer, request, _deadline=None):
        reply = replies[request["op"]]
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(forward, "_ask", ask)
    got, shared, rtt = forward.peer_info(me, peer)
    assert (
        got is not None
        and got.gpu_kind == "mps"
        and got.mem_avail is None
        and got.servers["lipsync"] == (True, 2)
    )
    assert shared is not None and "lipsync" in shared and rtt >= 0
    replies["info"] = {"ok": False, "error": "unknown op"}
    assert forward.peer_info(me, peer)[:2] == (None, ["lipsync"])
    replies["info"] = OSError("down")
    assert forward.peer_info(me, peer)[:2] == (None, None)


def test_consent_and_ensure_forward_use_the_given_peer_instead_of_a_route(store):
    # bug: peer= is ignored and the call fails with "has no route", or a missing consent is let through
    pair(store, "gpubox")
    peer = Peers(store).get("gpubox")
    with pytest.raises(MeshError, match="has not been allowed"):
        forward.consent(store, "p", "lipsync", None, peer=peer)
    Routes(store).allow("p", "gpubox", "lipsync", "fp-gpubox")
    assert forward.consent(store, "p", "lipsync", None, peer=peer) is peer


class DripPeer:
    """A paired peer whose gateway answers every request one byte at a time, 0.2 s apart."""

    def __init__(self, identity, client):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.port = self.sock.getsockname()[1]
        self.ctx = tlsctx.server_ctx(identity, [client.cert_pem.decode()])
        self.client_fp = client.fingerprint
        self.closed = threading.Event()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while not self.closed.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._drip, args=(conn,), daemon=True).start()

    def _drip(self, conn):
        try:
            tls, _ = tlsctx.server_handshake(self.ctx, conn, self.client_fp)
            tls.recv(4096)
            body = (
                b'{"ok":true,"servers":{"lipsync":{"running":true,"sessions":0}},"pad":"' + b"x" * 30 + b'"}'
            )
            reply = struct.pack(">H", len(body)) + body
            for i in range(len(reply)):
                if self.closed.is_set():
                    return
                tls.sendall(reply[i : i + 1])
                time.sleep(0.2)
        except OSError, MeshError:
            pass
        finally:
            conn.close()


def test_a_peer_that_drips_one_byte_at_a_time_cannot_hold_the_request_past_the_deadline(
    make_machine, monkeypatch
):
    # bug: only each read is timed, so a slow-drip peer keeps the request (and its thread) running for minutes
    monkeypatch.setattr(forward, "PROBE_SECONDS", 1.0)
    _, me = make_machine("me")
    _, them = make_machine("them")
    drip = DripPeer(them, me)
    peer = Peer("slow", them.fingerprint, "127.0.0.1", drip.port, 1)
    start = time.monotonic()
    try:
        assert forward.peer_info(me, peer)[:2] == (None, None)
        assert time.monotonic() - start < 1.0 + 0.5
    finally:
        drip.closed.set()
        drip.sock.close()


def test_ten_hung_peers_cannot_queue_a_healthy_one_behind_them(store, monkeypatch):
    # bug: a pool smaller than the peer count leaves the healthy peer waiting for hung ones, so it is "unreachable"
    monkeypatch.setattr(forward, "PROBE_SECONDS", 0.3)
    names = [f"stuck{i}" for i in range(10)]
    pair(store, *names, "ok")
    release = threading.Event()
    table = {n: (info(), ["lipsync"], 0.1) for n in names} | {"ok": (info("none"), ["lipsync"], 0.1)}
    try:
        peer, _ = forward.choose(
            store, None, "lipsync", None, info=answers(table, delay=dict.fromkeys(names, release))
        )
    finally:
        release.set()
    assert peer.name == "ok"


def test_a_truncated_info_reply_adds_the_full_share_list_from_list(store, monkeypatch):
    # bug: servers cut from a full info reply (truncated: true) are treated as not shared
    peer = Peer("amy", "fp", "127.0.0.1", 1, 1)
    me = ident.load_or_create(store)
    replies = {
        "info": {"ok": True, "truncated": True, "servers": {"a": {"running": True, "sessions": 0}}},
        "list": {"ok": True, "servers": ["a", "z"]},
    }
    monkeypatch.setattr(forward, "_ask", lambda _me, _peer, request, _deadline=None: replies[request["op"]])
    got, shared, _ = forward.peer_info(me, peer)
    assert got is not None and shared == ["a", "z"]
    del replies["info"]["truncated"]
    assert forward.peer_info(me, peer)[1] == ["a"]


def test_a_peer_that_failed_its_check_is_skipped_and_never_asked_about(store):
    # bug: the retry after a failed peer asks consent again, picks the failed peer, or hides why it was dropped
    pair(store, "best", "second")
    table = {"best": (info("cuda", 9), ["lipsync"], 0.1), "second": (info("none", 1), ["lipsync"], 0.1)}
    Routes(store).allow("p", "second", "lipsync", "fp-second")
    approver = Approver("yes")
    skip = {"best": "best: unreachable"}
    peer, _ = forward.choose(store, "p", "lipsync", approver, info=answers(table), exclude=skip)
    assert peer.name == "second" and approver.asked == []
    Routes(store).forget_peer("second")
    with pytest.raises(MeshError, match=r"best: unreachable.*second") as e:
        forward.choose(store, "p", "lipsync", None, info=answers(table), exclude=skip)
    assert "never falls back" in str(e.value)
