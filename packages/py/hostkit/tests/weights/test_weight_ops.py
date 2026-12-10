"""The gateway's `wlist` and `wfetch` ops over real TLS on loopback: A serves, B is paired with A, C is not."""

import os
import threading
import time

import pytest
from meshinfo.test_info_op import Live, ask, connect

from hostkit import weights
from hostkit.mesh import gateway, wire
from hostkit.mesh.peers import Peers
from hostkit.mesh.share import ShareSettings
from weightdata import CONTENT, PLUGIN_TOML, xet_link


class Ctx:
    """`world` shaped like the meshinfo one (a, b, c identities) for its `ask` and `connect` helpers."""

    def __init__(self, a, b, c):
        self.a, self.b, self.c = a.ident, b.ident, c


@pytest.fixture
def ops(world, request):
    """A serves, B is paired; `indirect` parameters are extra Gateway keywords."""
    a, b, c = world.machine("a"), world.machine("b", fill=False), world.machine("c", fill=False)
    world.trust(a, b)
    live = world.serve(a, **getattr(request, "param", {}))
    ctx = Ctx(a, b, c.ident)
    ctx.c = c.ident
    spec = a.spec

    def req(op, **kw):
        base = {"op": op, "plugin": a.manifest.id, "lock": spec.lock_digest}
        return {**base, **kw}

    def fetch(index, ident=None, **kw):
        """(reply header, raw bytes that followed it until the gateway closed)."""
        with connect(ctx, ident or ctx.b, live) as tls:
            wire.write_header(tls, req("wfetch", index=index, **kw))
            head = wire.read_header(tls)
            data = b""
            while chunk := tls.recv(65536):
                data += chunk
            return head, data

    return type(
        "O",
        (),
        {
            "a": a,
            "ctx": ctx,
            "live": live,
            "req": staticmethod(req),
            "fetch": staticmethod(fetch),
            "ask": staticmethod(lambda h, ident=None: ask(ctx, live, h, ident)),
        },
    )


def have(reply, n):
    bits = int(reply["have"], 16)
    return {i for i in range(n) if bits >> (len(reply["have"]) * 4 - 1 - i) & 1}


def test_wlist_names_verified_entries_and_wfetch_sends_one_header_then_the_raw_bytes_and_logs_them(ops):
    # bug: a different bitmap order, a size that is not the file's, bytes framed or sent after a close, no log line
    n = len(ops.a.spec.lock)
    assert have(ops.ask(ops.req("wlist")), n) == {0, 1, 2, 3}
    for i, entry in enumerate(ops.a.spec.lock):
        head, data = ops.fetch(i)
        assert head == {"ok": True, "size": entry.size} and data == CONTENT[entry.path]
    out = [line for line in ops.a.lines if "op=wfetch" in line]
    assert out and f"server={ops.a.manifest.id}" in out[0] and f"out={ops.a.spec.lock[0].size}" in out[0]


def test_sharing_off_refuses_both_ops_and_turning_it_on_needs_no_restart(ops):
    # bug: the setting read once at start, so it cannot be turned off; or ops answered while off
    ShareSettings(ops.a.store).set_weights(False)
    assert ops.ask(ops.req("wlist")) == {"ok": False, "error": "not shared"}
    assert ops.fetch(0)[0] == {"ok": False, "error": "not shared"}
    ShareSettings(ops.a.store).set_weights(True)
    assert ops.ask(ops.req("wlist"))["ok"] is True


@pytest.mark.parametrize(
    "op, change, error",
    [
        ("wfetch", {"index": "../x"}, "bad index"),
        ("wfetch", {"index": -1}, "bad index"),
        ("wfetch", {"index": 99}, "bad index"),
        ("wfetch", {"index": True}, "bad index"),
        ("wfetch", {"index": 1.0}, "bad index"),
        ("wfetch", {"index": None}, "bad index"),
        ("wlist", {"lock": "0" * 64}, "different weights"),
        ("wfetch", {"lock": "0" * 64, "index": 0}, "different weights"),
        ("wlist", {"lock": "XYZ"}, "bad request"),
        ("wlist", {"plugin": 5}, "bad request"),
        ("wlist", {"plugin": "p" * 129}, "bad request"),
        ("wlist", {"plugin": "dev.dock.nothere"}, "unknown plugin"),
        ("wfetch", {"plugin": "../../etc", "index": 0}, "unknown plugin"),
    ],
)
def test_bad_requests_are_refused_with_a_reason_and_nothing_is_sent(ops, op, change, error):
    # bug: a path-like or out-of-range index used, a lock digest not compared, a type not checked
    request = {**ops.req(op, **({"index": 0} if op == "wfetch" else {})), **change}
    assert ops.ask(request) == {"ok": False, "error": error}


def test_an_unpaired_machine_gets_nothing_and_no_file_is_opened(ops, monkeypatch):
    # bug: weight ops answered before the pin check
    opened = []
    real = os.open
    monkeypatch.setattr(os, "open", lambda p, *a, **k: (opened.append(p), real(p, *a, **k))[1])
    with pytest.raises(Exception):  # noqa: B017  the pinned handshake fails before any reply
        ops.fetch(0, ident=ops.ctx.c)
    with pytest.raises(Exception):  # noqa: B017
        ops.ask(ops.req("wlist"), ident=ops.ctx.c)
    assert not [p for p in opened if "blobs" in str(p)]


def test_a_changed_file_is_not_offered_or_sent_and_neither_is_a_link_leaving_its_root(ops, tmp_path):
    # bug: serving a file edited after it was verified; following a cache symlink to a file outside the root
    spec, hub = ops.a.spec, ops.a.hub
    tampered = next(i for i, e in enumerate(spec.lock) if e.path == "model.safetensors")
    blob = weights.blob_path(spec.lock[tampered], hub)
    blob.write_bytes(b"X" * len(CONTENT["model.safetensors"]))  # same size, new bytes and mtime
    assert tampered not in have(ops.ask(ops.req("wlist")), len(spec.lock))
    assert ops.fetch(tampered) == ({"ok": False, "error": "not available"}, b"")
    # a link out of the blobs folder to a file with the right content, which the memo even knows about
    outside = tmp_path / "outside.json"
    outside.write_bytes(CONTENT["config.json"])
    idx = next(i for i, e in enumerate(spec.lock) if e.path == "config.json")
    link = weights.final_path(spec, spec.lock[idx], hub)
    link.unlink()
    link.symlink_to(outside)
    st = outside.stat()
    ops.live.gw.verified.memo[str(outside.resolve())] = [
        st.st_size,
        st.st_mtime_ns,
        weights.expected_hash(spec.lock[idx]),
    ]
    assert ops.fetch(idx) == ({"ok": False, "error": "not available"}, b"")
    assert idx not in have(ops.ask(ops.req("wlist")), len(spec.lock))


def test_hf_blob_linked_into_the_shared_hub_blobs_is_served_and_other_links_are_not(ops, tmp_path):
    # bug: files of a new HF cache (repo blob -> <hub>/blobs/xx/<hash>) are never shared; or the extra root admits a
    # link leaving the hub or a `file` entry
    spec, hub = ops.a.spec, ops.a.hub
    n = len(spec.lock)
    idx = next(i for i, e in enumerate(spec.lock) if e.path == "model.safetensors")
    shared = xet_link(weights.blob_path(spec.lock[idx], hub), hub)
    ops.live.gw.verified.memo.clear()
    ops.live.gw._verify_pass()
    assert idx in have(ops.ask(ops.req("wlist")), n)
    assert ops.fetch(idx) == ({"ok": True, "size": spec.lock[idx].size}, CONTENT["model.safetensors"])
    outside = tmp_path / "outside.bin"
    outside.write_bytes(CONTENT["model.safetensors"])
    # bug: the shared file itself (<hub>/blobs/xx/<hash>) is a link leaving the hub and is followed
    shared.unlink()
    shared.symlink_to(outside)
    ops.live.gw.verified.memo.clear()
    ops.live.gw._verify_pass()
    assert idx not in have(ops.ask(ops.req("wlist")), n)
    assert ops.fetch(idx) == ({"ok": False, "error": "not available"}, b"")
    blob = weights.blob_path(spec.lock[idx], hub)
    blob.unlink()
    blob.symlink_to(outside)  # leaves the hub
    ops.live.gw.verified.memo.clear()
    ops.live.gw._verify_pass()
    assert idx not in have(ops.ask(ops.req("wlist")), n)
    assert ops.fetch(idx) == ({"ok": False, "error": "not available"}, b"")
    unet = next(i for i, e in enumerate(spec.lock) if e.kind == "file")
    xet_link(weights.final_path(spec, spec.lock[unet], hub), hub)  # a `file` entry linked into hub/blobs
    ops.live.gw.verified.memo.clear()
    ops.live.gw._verify_pass()
    assert unet not in have(ops.ask(ops.req("wlist")), n)
    assert ops.fetch(unet) == ({"ok": False, "error": "not available"}, b"")


class Spy:
    """Watches the descriptors the gateway opens for weight files, and can stall an open or the reads after the first."""

    def __init__(self, monkeypatch):
        self.fds, self.log = [], []  # log: ("read-start" | "read-end" | "close", fd), in order
        self.open_gate = self.read_gate = None
        self.opening, self.reading = threading.Event(), threading.Event()
        self.blocked = 0
        self.reads = 0
        self.free = 0  # reads that go through before the rest wait on read_gate
        real_open, real_read, real_close = os.open, os.read, os.close

        def op(path, flags, *a, **k):
            if flags & os.O_DIRECTORY or flags & (os.O_CREAT | os.O_WRONLY) or not flags & os.O_NOFOLLOW:
                return real_open(path, flags, *a, **k)
            if self.open_gate:
                self.opening.set()
                self.open_gate.wait(5)
            fd = real_open(path, flags, *a, **k)
            self.fds.append(fd)
            return fd

        def rd(fd, n):
            if fd not in self.fds:
                return real_read(fd, n)
            self.reads += 1
            self.log.append(("read-start", fd))
            if self.read_gate and self.reads > self.free:
                self.blocked += 1
                self.reading.set()
                self.read_gate.wait(5)
            data = real_read(fd, n)
            self.log.append(("read-end", fd))
            return data

        def cl(fd):
            if fd in self.fds:
                self.log.append(("close", fd))
            real_close(fd)

        monkeypatch.setattr(os, "open", op)
        monkeypatch.setattr(os, "read", rd)
        monkeypatch.setattr(os, "close", cl)

    def wait(self, check, seconds=5.0):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if check():
                return True
            time.sleep(0.01)
        return check()

    def closed(self):
        return bool(self.fds) and all(("close", fd) in self.log for fd in self.fds)


@pytest.fixture
def spy(monkeypatch):
    monkeypatch.setattr(gateway, "WEIGHT_CHUNK", 16)
    return Spy(monkeypatch)


def model_index(ops):
    return next(i for i, e in enumerate(ops.a.spec.lock) if e.path == "model.safetensors")


@pytest.mark.parametrize("ops", [{"refresh_seconds": 0.05}], indirect=True)
@pytest.mark.parametrize("stage", ["open", "read"])
def test_a_transfer_cancelled_mid_open_or_mid_read_closes_its_file_after_the_pending_call_ends(
    ops, spy, stage
):
    # bug: the descriptor closed while a worker thread still reads it (or reused), or never closed when the open was cancelled
    if stage == "open":
        spy.open_gate = threading.Event()
    else:
        spy.read_gate = threading.Event()
        spy.free = 1  # the first read goes through, the second one stalls
    gate = spy.open_gate or spy.read_gate
    with connect(ops.ctx, ops.ctx.b, ops.live) as tls:
        wire.write_header(tls, ops.req("wfetch", index=model_index(ops)))
        assert (spy.opening if stage == "open" else spy.reading).wait(5)
        Peers(ops.a.store).remove(ops.ctx.b.name)  # the gateway cuts the session of a forgotten peer
        assert spy.wait(lambda: not ops.live.gw._tasks)
        assert not any(kind == "close" for kind, _ in spy.log)  # still inside the pending call
        gate.set()
        assert spy.wait(spy.closed)
    if stage == "read":
        last_read = max(i for i, (kind, _) in enumerate(spy.log) if kind == "read-end")
        assert spy.log.index(("close", spy.fds[0])) > last_read
        assert spy.wait(
            lambda: any("op=wfetch" in x and "out=16" in x for x in ops.a.lines)
        )  # the bytes really sent


@pytest.mark.parametrize(
    "ops",
    [
        {"max_weight_per_peer": 2, "max_weight_transfers": 4},
        {"max_weight_per_peer": 4, "max_weight_transfers": 2},
    ],
    indirect=True,
)
def test_over_the_per_peer_or_total_cap_a_fetch_is_busy_and_a_finished_one_frees_its_slot(ops, spy):
    # bug: no cap on concurrent weight transfers, a cap that counts only one dimension, a slot never given back
    idx = model_index(ops)
    spy.read_gate = threading.Event()  # every read stalls
    held = []
    for _ in range(2):
        tls = connect(ops.ctx, ops.ctx.b, ops.live)
        wire.write_header(tls, ops.req("wfetch", index=idx))
        held.append(tls)
    assert spy.wait(lambda: spy.blocked == 2)
    assert ops.fetch(idx) == ({"ok": False, "error": "busy"}, b"")
    spy.read_gate.set()
    for tls in held:
        with tls:
            assert wire.read_header(tls) == {"ok": True, "size": len(CONTENT["model.safetensors"])}
    assert spy.wait(lambda: ops.fetch(idx)[0].get("ok") is True, 5)


@pytest.mark.parametrize("ops", [{"min_weight_rate": 10**9, "weight_rate_grace": 0.0}], indirect=True)
def test_a_transfer_below_the_minimum_rate_is_cut_and_logs_the_bytes_really_sent(ops, spy):
    # bug: only an idle timeout, so a reader that drips a few bytes holds a transfer slot for ever; a log line with out=0
    head, data = ops.fetch(model_index(ops))
    assert head["ok"] is True and 0 < len(data) < len(CONTENT["model.safetensors"])
    assert spy.wait(lambda: any(f"out={len(data)} " in x and "too slow" in x for x in ops.a.lines))


@pytest.mark.parametrize(
    "where", ["file-subfolder", "hf-blobs-folder", "hf-snapshot-subfolder", "hub-blobs-folder", "fifo"]
)
def test_a_folder_swapped_after_the_checks_or_a_fifo_is_never_served(ops, monkeypatch, tmp_path, where):
    # bug: O_NOFOLLOW guards only the last component, so a parent folder swapped for a link after the resolve and the
    # root check still serves a file from elsewhere; a FIFO blocks the thread that opens it
    spec, hub = ops.a.spec, ops.a.hub
    path = {
        "file-subfolder": "m/unet.bin",
        "hf-blobs-folder": "model.safetensors",
        "hf-snapshot-subfolder": "onnx/sub/deep.bin",
        "hub-blobs-folder": "model.safetensors",
        "fifo": "model.safetensors",
    }[where]
    idx, entry = next((i, e) for i, e in enumerate(spec.lock) if e.path == path)
    evil = tmp_path / "evil"
    evil.mkdir()
    final = weights.final_path(spec, entry, hub)
    bad = b"E" * entry.size
    swapped = []

    def swap():
        if where == "file-subfolder":
            folder, name = final.parent, final.name
        elif where == "hf-blobs-folder":
            folder, name = weights.blob_path(entry, hub).parent, weights.blob_path(entry, hub).name
        elif where == "hub-blobs-folder":  # <hub>/blobs/xx, where the repo blob's link points
            folder, name = shared.parent, shared.name
        else:  # the snapshot's onnx/ folder: the link inside it resolves into blobs/ before the swap
            folder, name = final.parent.parent, "sub/deep.bin"
        (evil / name).parent.mkdir(parents=True, exist_ok=True)
        (evil / name).write_bytes(bad)
        st = weights.blob_path(entry, hub).stat() if entry.kind == "hf" else final.stat()
        os.utime(evil / name, ns=(st.st_atime_ns, st.st_mtime_ns))  # even the mtime the memo holds
        folder.rename(folder.with_name(folder.name + ".orig"))
        folder.symlink_to(evil, target_is_directory=True)
        swapped.append(folder)

    shared = None
    if (
        where == "hub-blobs-folder"
    ):  # the repo blob is a link into <hub>/blobs/xx/<hash>, verified before the swap
        shared = xet_link(weights.blob_path(entry, hub), hub)
        ops.live.gw.verified.memo.clear()
        ops.live.gw._verify_pass()
    real_root = weights.allowed_root

    def hook(spec_, entry_, hub_=weights.HUB):
        out = real_root(spec_, entry_, hub_)  # the root check passes, then the swap comes before the open
        if entry_.path == path and not swapped and where != "fifo":
            swap()
        return out

    monkeypatch.setattr(weights, "allowed_root", hook)
    fifo = weights.blob_path(entry, hub)
    if where == "fifo":
        fifo.unlink()
        os.mkfifo(fifo)
    try:
        head, data = ops.fetch(idx)
    finally:
        if where == "fifo":  # frees a thread an old open would be stuck in
            try:
                os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
            except OSError:
                pass
    assert bad not in data
    if where == "hf-snapshot-subfolder":
        assert data in (b"", CONTENT[path])  # the bytes come from blobs/, whatever the snapshot folder became
    else:
        assert (head, data) == ({"ok": False, "error": "not available"}, b"")


def test_one_unreadable_plugin_does_not_stop_the_verify_pass(world, monkeypatch, make_plugin):
    # bug: a plugin whose lock cannot be read ends the whole pass, so no later plugin is ever verified
    m = world.machine("a")
    other = PLUGIN_TOML.replace("dev.dock.sample", "dev.dock.other").replace('name = "go"', 'name = "go2"')
    m.store.install(make_plugin(name="other", toml=other))
    real, calls = m.store.get, []

    def get(pid):
        calls.append(pid)
        if len(calls) == 1:
            raise OSError("lock unreadable")
        return real(pid)

    monkeypatch.setattr(m.store, "get", get)
    world.serve(m)
    assert len(calls) == 2 and any("mesh: verified" in line for line in m.lines)


def test_the_verify_pass_does_not_run_while_sharing_is_off(world):
    # bug: hashing gigabytes at start for a machine that shares nothing
    m = world.machine("a")
    world.serve(m, sharing=False)
    assert not (m.store.home / "mesh" / "weights-verified.json").exists()
    assert not any("verified" in line for line in m.lines)


def test_the_verify_pass_forgets_memo_entries_of_files_nobody_declares(world):
    # bug: the memo growing for ever
    m = world.machine("a")
    seeded = weights.Verified(m.store)
    seeded.memo["/nowhere/else"] = [1, 2, "h"]
    seeded._save()
    world.serve(m)
    memo = weights.Verified(m.store).memo
    assert "/nowhere/else" not in memo and len(memo) == 4


def test_a_second_verify_start_while_one_runs_does_nothing_and_done_is_set_when_it_ends(world, monkeypatch):
    # bug: a second pass started, or verify_done set by the call that declined to start one; no way to stop a pass
    m = world.machine("a")
    ShareSettings(m.store).set_weights(True)
    gate, calls, stops = threading.Event(), [], []
    real = weights.local_have

    def slow(spec, hub, verified, **kw):
        calls.append(1)
        stops.append(kw.get("stop"))
        gate.wait(5)
        return real(spec, hub, verified)

    monkeypatch.setattr(weights, "local_have", slow)
    gw = gateway.Gateway(
        m.ident, Peers(m.store), {}, port=0, bind="127.0.0.1", emit=m.lines.append, store=m.store, hub=m.hub
    )
    live = Live(gw)
    try:
        end = time.monotonic() + 5
        while not calls and time.monotonic() < end:
            time.sleep(0.01)
        gw._start_verify()  # one is running
        assert not gw.verify_done.is_set() and len(calls) == 1
        gate.set()
        assert gw.verify_done.wait(5)
    finally:
        gate.set()
        live.stop()
    assert stops[0] is not None and stops[0]()  # close() told the pass to stop


def test_a_gateway_with_no_weight_plugins_finishes_its_verify_pass_without_a_memo(world, store):
    # bug: hashing or writing a memo when nothing declares weights, or never finishing
    from hostkit.mesh import gateway
    from hostkit.mesh import identity as ident
    from hostkit.mesh.peers import Peers
    from meshinfo.test_info_op import Live

    gw = gateway.Gateway(
        ident.load_or_create(store, name="solo"),
        Peers(store),
        {},
        port=0,
        bind="127.0.0.1",
        emit=lambda _l: None,
        store=store,
    )
    live = Live(gw)
    try:
        assert gw.verify_done.wait(5)
        assert not (store.home / "mesh" / "weights-verified.json").exists()
    finally:
        live.stop()
