"""Copying weights before a server starts: bounded, silent when nothing is missing, never an error on the start path."""

import socket
import time

import pytest
from hostkit import server, weights
from hostkit.mesh import identity as ident
from hostkit.mesh import pull
from hostkit.mesh.peers import Peer, Peers

from test_pull import bare


@pytest.fixture(autouse=True)
def _fresh_notice_memory():
    pull._said_none.clear()  # "nobody had them" is said once per process: tests must not see each other's
    yield
    pull._said_none.clear()


@pytest.fixture
def pair(world):
    a, b = world.machine("a"), bare(world, "b")
    world.trust(a, b)
    world.serve(a)
    world.know(b, a)
    return a, b


def test_prefetch_copies_missing_weights_from_a_sharing_peer_and_says_so(pair):
    # bug: the server starts before the copy, or the user is not told what happened
    a, b = pair
    notes = []
    pull.prefetch(b.store, b.manifest, notes.append, 30, hub=b.hub)
    assert weights.missing(b.spec, b.hub) == []
    assert len(notes) == 2 and "a" in notes[1]


def test_prefetch_contacts_no_peer_when_nothing_is_missing(pair):
    # bug: every server start asks the LAN even though the weights are there
    a, b = pair
    world_fill = [e for e in b.spec.lock]
    for e in world_fill:
        if e.kind == "hf":
            weights.write_verified(e, [_content(e)], b.spec, b.hub)
    notes = []
    pull.prefetch(b.store, b.manifest, notes.append, 30, hub=b.hub)
    assert notes == [] and not any("op=w" in line for line in a.lines)


def _content(entry):
    from weightdata import CONTENT

    return CONTENT[entry.path]


def test_prefetch_with_a_hanging_peer_returns_within_the_limit(world):
    # bug: a peer that accepts and never answers stalls the server start for minutes
    a, b = world.machine("a"), bare(world, "b")
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    Peers(b.store).add(
        Peer(
            name="hang",
            fingerprint=a.ident.fingerprint,
            address="127.0.0.1",
            port=listener.getsockname()[1],
            proto=1,
            cert_pem=a.ident.cert_pem.decode(),
        )
    )
    ident.load_or_create(b.store)
    notes = []
    t = time.monotonic()
    try:
        pull.prefetch(b.store, b.manifest, notes.append, 2, hub=b.hub)
    finally:
        listener.close()
    assert time.monotonic() - t < 7
    assert len(notes) == 2 and weights.missing(b.spec, b.hub)


def test_prefetch_never_raises_and_a_zero_limit_does_nothing(manifest, store, hub, monkeypatch):
    # bug: a failing pull aborts the server start; a disabled limit still copies
    def boom(*a, **k):
        raise RuntimeError("kaput")

    monkeypatch.setattr(pull, "pull", boom)
    Peers(store).add(Peer(name="p", fingerprint="f" * 64, address="127.0.0.1", port=1, proto=1, cert_pem="x"))
    notes = []
    pull.prefetch(store, manifest, notes.append, 30, hub=hub)
    assert "kaput" in notes[-1]
    notes.clear()
    pull.prefetch(store, manifest, notes.append, 0, hub=hub)
    assert notes == []


@pytest.mark.parametrize("up", [False, True])
def test_ensure_prefetches_only_when_the_server_is_not_running(store, monkeypatch, up):
    # bug: prefetch runs for a healthy server, or after the start instead of before it
    calls = []
    monkeypatch.setattr(server, "healthy", lambda *a, **k: up)
    monkeypatch.setattr(server, "_start", lambda *a, **k: calls.append("start"))

    class Spec:
        port, health = 1, "/"

    class M:
        id = "x.y"
        server = Spec()

    monkeypatch.setattr(store, "server_granted", lambda m: True)
    server.ensure(store, M(), print, lambda: False, prefetch=lambda m: calls.append("prefetch"))
    assert calls == ([] if up else ["prefetch", "start"])


def test_weights_timeout_setting(store):
    # bug: wrong default, or an invalid value kept instead of replaced
    assert store.weights_timeout() == 600
    cfg = store.home / "config.toml"
    for text, want in (("0", 0), ("90", 90), ("-1", 600), ('"x"', 600), ("86401", 600)):
        cfg.write_text(f"[mesh]\nweights_timeout = {text}\n")
        assert store.weights_timeout() == want


def test_prefetch_is_silent_and_contacts_nobody_without_paired_machines(world):
    # bug: a user who never paired is told about copying on every server start
    b = bare(world, "b")
    notes = []
    pull.prefetch(b.store, b.manifest, notes.append, 30, hub=b.hub)
    assert notes == [] and weights.missing(b.spec, b.hub)


def test_nobody_had_them_is_said_once_per_process_and_the_limit_is_read_only_when_copying(world, tmp_path):
    # bug: the same notice on every start until weights exist; an invalid [mesh] weights_timeout warned about on
    # every start, even when nothing is copied
    a, b = world.machine("a"), bare(world, "b")
    world.trust(a, b)
    world.serve(a, sharing=False)  # a is paired but shares nothing
    world.know(b, a)
    warned = []
    b.store.notice = warned.append
    (b.store.home / "config.toml").write_text("[mesh]\nweights_timeout = -5\n")
    full = world.machine("full")
    pull.prefetch(full.store, full.manifest, [].append, full.store.weights_timeout, hub=full.hub)
    assert warned == []  # nothing missing: the limit was not read
    notes = []
    for _ in range(3):
        pull.prefetch(b.store, b.manifest, notes.append, b.store.weights_timeout, hub=b.hub)
    assert len(notes) == 2 and "no paired machine" in notes[1]
    assert len(warned) == 1  # read once, for the one real attempt


def test_prefetch_cancelled_during_the_copy_leaves_no_file_and_does_not_raise(pair):
    # bug: Ctrl-C during the copy leaves a half file, or surfaces as an error from the prefetch
    a, b = pair
    notes = []
    pull.prefetch(b.store, b.manifest, notes.append, 30, hub=b.hub, cancelled=lambda: True)
    assert weights.missing(b.spec, b.hub) and not parts_of(b)
    missing = len(weights.missing(b.spec, b.hub))
    # bug: Ctrl-C is reported as "copy failed" / "no paired machine had them" and the next start skips the copy
    assert notes[1] == f"{_name(b)}: copy cancelled; {missing} will download on first use"
    pull.prefetch(b.store, b.manifest, [].append, 30, hub=b.hub)
    assert weights.missing(b.spec, b.hub) == []


def _name(m):
    return m.manifest.id.rsplit(".", 1)[-1]


def test_a_peer_that_was_down_is_asked_again_on_the_next_start(pair, monkeypatch):
    # bug: one unreachable moment is remembered as "no paired machine had them" for the rest of the process
    a, b = pair
    real = pull._ask
    up = []

    def ask(*args, **kw):
        if not up:
            raise OSError("down")
        return real(*args, **kw)

    monkeypatch.setattr(pull, "_ask", ask)
    notes = []
    pull.prefetch(b.store, b.manifest, notes.append, 30, hub=b.hub)
    assert "no paired machine" not in notes[1] and weights.missing(b.spec, b.hub)
    up.append(1)
    pull.prefetch(b.store, b.manifest, notes.append, 30, hub=b.hub)
    assert weights.missing(b.spec, b.hub) == []


def parts_of(m):
    return [p for p in m.hub.rglob("*") if p.name.endswith(".part")]


def test_a_peer_that_stalls_mid_transfer_is_cut_at_the_limit_and_leaves_no_file(pair):
    # bug: a peer that sends the header and then nothing holds the server start past the limit, or leaves a part file
    import asyncio

    from hostkit.mesh import gateway

    a, b = pair

    async def stall(header, writer, fp, count):
        await gateway._write_header(writer, {"ok": True, "size": a.spec.lock[header["index"]].size})
        await asyncio.sleep(30)
        return ""

    a.live.gw._wfetch = stall
    notes = []
    t = time.monotonic()
    pull.prefetch(b.store, b.manifest, notes.append, 2, hub=b.hub)
    assert time.monotonic() - t < 7
    missing = len(weights.missing(b.spec, b.hub))
    assert notes[1] == f"{_name(b)}: copy did not finish; {missing} will download on first use"
    assert weights.missing(b.spec, b.hub) and not parts_of(b)
    # bug: a timed-out copy is remembered as "nobody had them" and never retried in this process
    asked = sum("op=wlist" in line for line in a.lines)
    pull.prefetch(b.store, b.manifest, [].append, 2, hub=b.hub)
    assert sum("op=wlist" in line for line in a.lines) > asked


def _ensure_with(store, monkeypatch, healthy, cancelled, starts):
    monkeypatch.setattr(server, "healthy", healthy)
    monkeypatch.setattr(server, "_start", lambda *a, **k: starts.append(1))
    monkeypatch.setattr(store, "server_granted", lambda m: True)

    class Spec:
        port, health = 1, "/"

    class M:
        id = "x.y"
        server = Spec()

    return lambda: server.ensure(store, M(), print, cancelled, prefetch=lambda m: None)


def test_ensure_stops_when_cancelled_during_the_copy_and_does_not_start_a_second_server(store, monkeypatch):
    # bug: Ctrl-C during the copy still starts the server; a server another dock started meanwhile is started twice
    starts = []
    run = _ensure_with(store, monkeypatch, lambda *a, **k: False, lambda: True, starts)
    with pytest.raises(KeyboardInterrupt):
        run()
    answers = iter([False, True])  # healthy: no before the copy, yes after it
    run = _ensure_with(store, monkeypatch, lambda *a, **k: next(answers), lambda: False, starts)
    assert run() is None
    assert starts == []
    # bug: order of the checks flips: cancelled and already healthy after the copy must still raise (Ctrl-C wins)
    answers = iter([False, True])
    run = _ensure_with(store, monkeypatch, lambda *a, **k: next(answers), lambda: True, starts)
    with pytest.raises(KeyboardInterrupt):
        run()
    assert starts == []
