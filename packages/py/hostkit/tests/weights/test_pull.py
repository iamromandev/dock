"""`pull`: copy a plugin's missing weight files from a sharing peer over real TLS, each checked against the lock."""

import os
import socket
import threading
import time

import pytest
from hostkit import weights
from hostkit.mesh import identity as ident
from hostkit.mesh import pull, tlsctx, wire
from hostkit.mesh.peers import Peer, Peers
from hostkit.mesh.wire import MeshError
from weightdata import CONTENT


def final_files(m):
    """The hf files present in a machine's hub (the sample's `file` entry lives under the shared fake home)."""
    return sorted(
        e.path for e in m.spec.lock if e.kind == "hf" and weights.final_path(m.spec, e, m.hub).exists()
    )


def bare(world, name):
    """A machine with none of the hf files (the `file` entry lives under the home all test machines share)."""
    m = world.machine(name, fill=False)
    world.fill(m, skip=("config.json", "model.safetensors", "onnx/sub/deep.bin"))
    return m


def parts(m):
    return [p for p in m.hub.rglob("*") if p.name.endswith(".part")]


@pytest.fixture
def pair(world):
    """b pulls from a (a has every file, sharing on)."""
    a, b = world.machine("a"), bare(world, "b")
    world.trust(a, b)
    world.serve(a)
    world.know(b, a)
    return a, b


def test_pull_copies_every_missing_file_checked_and_reports_progress_then_says_already_present(pair):
    # bug: files not copied or copied wrong, progress not adding up to the total, a fetch sent for what is present
    a, b = pair
    seen = []
    res = pull.pull(
        b.store, b.manifest.id, hub=b.hub, progress=lambda done, total, path: seen.append((done, total))
    )
    assert res.peer == a.ident.name and res.missing_after == 0 and res.skipped == []
    hf = [e for e in b.spec.lock if e.kind == "hf"]
    assert sorted(res.copied) == sorted(e.path for e in hf) == final_files(b)
    assert res.bytes == sum(e.size for e in hf)
    for e in hf:
        assert weights.final_path(b.spec, e, b.hub).read_bytes() == CONTENT[e.path]
    assert seen[-1] == (res.bytes, res.bytes)
    fetches = sum("op=wfetch" in line for line in a.lines)
    again = pull.pull(b.store, b.manifest.id, hub=b.hub)
    assert again.already and again.peer is None and again.copied == []
    assert sum("op=wfetch" in line for line in a.lines) == fetches  # nothing asked of the peer


def test_a_flipped_byte_is_rejected_leaves_no_file_and_is_reported(pair):
    # bug: a corrupt file installed because the peer is paired, or a part file left behind
    a, b = pair
    entry = next(e for e in a.spec.lock if e.path == "model.safetensors")
    blob = weights.blob_path(entry, a.hub)
    st = blob.stat()
    data = bytearray(blob.read_bytes())
    data[0] ^= 1
    blob.write_bytes(bytes(data))
    os.utime(blob, ns=(st.st_atime_ns, st.st_mtime_ns))  # the memo still matches: only the hash can tell
    res = pull.pull(b.store, b.manifest.id, hub=b.hub)
    assert ("model.safetensors", "hash mismatch") in res.skipped
    assert res.missing_after == 2 and res.copied == [
        "config.json"
    ]  # the corrupt peer is not used for the rest
    assert "model.safetensors" not in final_files(b) and parts(b) == []


class Fake:
    """A paired machine whose gateway is hand-made: `wlist` says it has everything, `wfetch` does `behave`."""

    def __init__(self, world, b, name, behave, tmp_path, wlist=None):
        from hostkit.store import Store

        self.wlist, self.fetches = (
            wlist,
            [],
        )  # a fixed wlist reply (None: has everything); lock indexes fetched
        self.ident = ident.load_or_create(Store(tmp_path / name, notice=lambda _m: None), name=name)
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen()
        self.behave = behave
        Peers(b.store).add(
            Peer(
                name=name,
                fingerprint=self.ident.fingerprint,
                address="127.0.0.1",
                port=self.listener.getsockname()[1],
                proto=1,
            )
        )
        threading.Thread(target=self.run, args=(len(b.spec.lock), b.spec.lock), daemon=True).start()

    def run(self, n, lock):
        ctx = tlsctx.server_ctx(self.ident)
        while True:
            try:
                conn = self.listener.accept()[0]
                tls, _ = tlsctx.server_handshake(ctx, conn, None)
                with tls:
                    head = wire.read_header(tls)
                    if head.get("op") == "wlist":
                        wire.write_header(
                            tls, self.wlist or {"ok": True, "have": weights.to_bitmap(range(n), n)}
                        )
                    else:
                        self.fetches.append(head["index"])
                        self.behave(tls, head, lock[head["index"]])
            except OSError, MeshError:
                if self.listener.fileno() < 0:
                    return

    def close(self):
        self.listener.close()


@pytest.mark.parametrize("how", ["cut", "bigger-size", "older-dock", "busy", "not-available"])
def test_a_cut_stream_a_size_that_differs_from_the_lock_and_an_older_dock_install_nothing(
    world, tmp_path, how
):
    # bug: a half file installed, a peer-sent size trusted over the lock, an old peer counted as sharing, a busy peer
    # retried file by file, a per-file refusal abandoning the peer's other files
    b = bare(world, "b")

    def behave(tls, head, entry):
        if how == "older-dock":
            wire.write_header(tls, {"ok": False, "error": "unknown op"})
        elif how in ("busy", "not-available"):
            wire.write_header(tls, {"ok": False, "error": how.replace("-", " ")})
        elif how == "bigger-size":
            wire.write_header(tls, {"ok": True, "size": entry.size + 5})
            tls.sendall(CONTENT[entry.path] + b"extra")
        else:
            wire.write_header(tls, {"ok": True, "size": entry.size})
            tls.sendall(CONTENT[entry.path][: entry.size // 2])

    fake = Fake(world, b, "fake", behave, tmp_path)
    try:
        res = pull.pull(b.store, b.manifest.id, hub=b.hub)
    finally:
        fake.close()
    assert final_files(b) == [] and parts(b) == [] and res.copied == []
    # a refusal of one file goes on with the peer's next file; any other failure moves on to the next peer
    assert len(fake.fetches) == (3 if how == "not-available" else 1)
    if how == "older-dock":  # unknown op on wfetch only; wlist was answered, so the fetches fail one by one
        assert res.missing_after == 3
    else:
        assert res.missing_after == 3 and res.skipped and res.peer is None


@pytest.mark.parametrize(
    "reply, skipped",
    [
        ({"ok": False, "error": "unknown op"}, []),
        ({"ok": False, "error": "not shared"}, []),
        ({"ok": False, "error": "too many files"}, [("fake", "too many files to share")]),
        ({"ok": True, "have": "ff"}, []),  # wrong length
        ({"ok": True, "have": 5}, []),
        ({"ok": True, "have": "f" * 5000}, []),
        ({"ok": True, "have": "F"}, []),  # not lowercase hex
        ({"ok": True, "have": "g"}, []),
    ],
)
def test_a_peer_that_cannot_make_an_offer_is_skipped_and_nothing_is_fetched(world, tmp_path, reply, skipped):
    # bug: an older or malformed peer raising out of pull, fetched from anyway, or a too-big lock silently ignored
    b = bare(world, "b")
    fake = Fake(world, b, "fake", lambda *a: pytest.fail("fetched"), tmp_path, wlist=reply)
    try:
        res = pull.pull(b.store, b.manifest.id, hub=b.hub)
    finally:
        fake.close()
    assert fake.fetches == [] and res.peer is None and res.copied == [] and res.skipped == skipped
    assert res.missing_after == len(weights.missing(b.spec, b.hub)) == 3


def test_a_file_the_peer_will_not_give_is_skipped_and_the_rest_still_come_from_it(world, tmp_path):
    # bug: one refused file dropping a good peer, or a refused file reported as copied
    b = bare(world, "b")

    def behave(tls, head, entry):
        if entry.path == "config.json":
            wire.write_header(tls, {"ok": False, "error": "not available"})
        else:
            wire.write_header(tls, {"ok": True, "size": entry.size})
            tls.sendall(CONTENT[entry.path])

    fake = Fake(world, b, "fake", behave, tmp_path)
    try:
        res = pull.pull(b.store, b.manifest.id, hub=b.hub)
    finally:
        fake.close()
    assert sorted(res.copied) == ["model.safetensors", "onnx/sub/deep.bin"] and res.peer == "fake"
    assert res.missing_after == 1 and [p for p, _ in res.skipped] == ["config.json"]


def test_cancelling_ends_a_pull_stalled_on_a_silent_peer_within_a_poll(world, tmp_path):
    # bug: cancelled() looked at only between chunks, so a peer that sends nothing holds a cancelled pull for the idle limit
    b = bare(world, "b")
    gate = threading.Event()

    def behave(tls, head, entry):
        wire.write_header(tls, {"ok": True, "size": entry.size})
        gate.wait(10)

    fake = Fake(world, b, "fake", behave, tmp_path)
    start = time.monotonic()
    try:
        res = pull.pull(b.store, b.manifest.id, hub=b.hub, cancelled=lambda: time.monotonic() - start > 0.3)
    finally:
        gate.set()
        fake.close()
    assert time.monotonic() - start < 4 and res.copied == [] and parts(b) == []


def test_progress_is_throttled_but_the_last_report_always_comes():
    # bug: a callback per 64 KiB chunk flooding the terminal, or the final 100 % swallowed by the throttle
    now, seen = [0.0], []
    report = pull._throttled(lambda done, total, path: seen.append(done), clock=lambda: now[0])
    for i in range(1, 101):
        now[0] += 0.001
        report(i, 100, "x")
    assert len(seen) <= 3 and seen[0] == 1 and seen[-1] == 100


def test_the_peer_that_has_everything_is_used_and_no_peer_or_no_sharing_peer_is_said_plainly(world, tmp_path):
    # bug: the first peer used whatever it holds; a silent success with nothing copied; no pairing not explained
    b = bare(world, "b")
    with pytest.raises(MeshError, match="no machines paired"):
        pull.pull(b.store, b.manifest.id, hub=b.hub)
    poor, full = world.machine("poor", fill=False), world.machine("full")
    world.fill(poor, skip=("config.json", "model.safetensors"))  # keeps only the nested file
    for m in (poor, full):
        world.trust(m, b)
        world.serve(m)
        world.know(b, m)
    res = pull.pull(b.store, b.manifest.id, hub=b.hub)
    assert res.peer == "full" and res.missing_after == 0
    from hostkit.mesh.share import ShareSettings

    ShareSettings(poor.store).set_weights(False)
    ShareSettings(full.store).set_weights(False)
    c = bare(world, "c")
    world.know(c, poor)
    world.know(c, full)
    world.trust(poor, c)
    world.trust(full, c)
    res = pull.pull(c.store, c.manifest.id, hub=c.hub)
    assert res.peer is None and res.missing_after == 3 and not res.copied


def test_choose_source_prefers_full_cover_then_more_files_then_the_faster_then_the_name():
    # bug: a partial peer beating a complete one, or an unstable pick between equals
    p = lambda n: Peer(name=n, fingerprint=n, address="x", port=1, proto=1)  # noqa: E731
    offers = [
        (p("part"), {1}, 0.001),
        (p("slow"), {1, 2, 3}, 0.5),
        (p("fast"), {1, 2, 3}, 0.1),
        (p("also"), {1, 2, 3}, 0.1),
    ]
    assert pull.choose_source(offers, {1, 2, 3}).name == "also"
    assert pull.choose_source(offers[:1], {1, 2}).name == "part"  # covers some: still better than nothing
    assert pull.choose_source([(p("none"), set(), 0.1)], {1}) is None
    assert pull.choose_source([], {1}) is None
