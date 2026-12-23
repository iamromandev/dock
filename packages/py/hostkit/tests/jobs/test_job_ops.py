"""The job ops of the gateway over real TLS on loopback: A serves (jobs on), B and D are paired with A, C is not."""

import json
import os
import socket
import stat
import sys
import time
from pathlib import Path

import pytest
from hostkit.mesh import gateway, jobs, tlsctx, wire
from hostkit.mesh.jobs import JobRunner, JobStore, jobs_root
from hostkit.mesh.peers import Peer, Peers
from hostkit.mesh.share import ShareSettings
from meshinfo.test_info_op import Live

from jobdata import INSTALLED, PLUGIN, body, entry, read_exact, request, wait_for

DATA = b"hello talk"


class Client:
    """One identity talking to A's gateway: every call is one connection, as the real client does it."""

    def __init__(self, live, server_fp, ident):
        self.live, self.server_fp, self.ident = live, server_fp, ident

    def connect(self):
        sock = socket.create_connection(("127.0.0.1", self.live.gw.port), 5)
        tls, _ = tlsctx.client_handshake(tlsctx.client_ctx(self.ident), sock, self.server_fp)
        tls.settimeout(5)
        return tls

    def call(self, header):
        with self.connect() as tls:
            wire.write_header(tls, header)
            return wire.read_header(tls)

    def submit(self, req, announce=None):
        raw = body(req)
        with self.connect() as tls:
            wire.write_header(tls, {"op": "jsubmit", "size": len(raw) if announce is None else announce})
            ack = wire.read_header(tls)
            if not ack["ok"]:
                return ack
            tls.sendall(raw)
            return wire.read_header(tls)

    def put(self, n, index, data):
        with self.connect() as tls:
            wire.write_header(tls, {"op": "jput", "n": n, "index": index})
            ack = wire.read_header(tls)
            if not ack["ok"]:
                return ack
            tls.sendall(data)
            return wire.read_header(tls)

    def listing(self):
        with self.connect() as tls:
            wire.write_header(tls, {"op": "jlist"})
            head = wire.read_header(tls)
            return json.loads(read_exact(tls, head["size"]))["jobs"] if head["ok"] else head

    def log(self, n, offset=0):
        with self.connect() as tls:
            wire.write_header(tls, {"op": "jlog", "n": n, "offset": offset})
            head = wire.read_header(tls)
            return (head, read_exact(tls, head["size"])) if head["ok"] else (head, b"")


def sleeper(tmp_path):
    path = tmp_path / "sleeper"
    path.write_text(f"#!{sys.executable}\nimport time\nprint('started', flush=True)\ntime.sleep(60)\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


@pytest.fixture
def ops(make_machine, tmp_path, request):
    a_store, a = make_machine("a")
    _, b = make_machine("b")
    _, d = make_machine("d")
    _, c = make_machine("c")
    for other in (b, d):
        Peers(a_store).add(
            Peer(
                name=other.name,
                fingerprint=other.fingerprint,
                address="127.0.0.1",
                port=0,
                proto=1,
                cert_pem=other.cert_pem.decode(),
            )
        )
    opts = getattr(request, "param", {})
    js = JobStore(jobs_root(a_store), installed=lambda: dict(INSTALLED))

    def spawn(argv, cwd, log, on_start, **_kw):
        on_start(os.getpid(), None)
        (Path(cwd) / "result.wav").write_bytes(b"wav")
        log.write_text("dubbed\n")
        return 0

    if opts.get("sleeper"):
        runner = JobRunner(js, sleeper(tmp_path), poll=0.05)
    else:
        runner = JobRunner(js, "/bin/dock", spawn=spawn, poll=0.05)
    runner.start()
    ShareSettings(a_store).set_jobs(True)
    lines: list[str] = []
    gw = gateway.Gateway(
        a,
        Peers(a_store),
        {},
        port=0,
        bind="127.0.0.1",
        emit=lines.append,
        store=a_store,
        jobstore=js,
        job_runner=runner,
        **opts.get("gateway", {}),
    )
    live = Live(gw)
    made = type(
        "O",
        (),
        {
            "store": a_store,
            "js": js,
            "live": live,
            "lines": lines,
            "b": Client(live, a.fingerprint, b),
            "d": Client(live, a.fingerprint, d),
            "c": Client(live, a.fingerprint, c),
            "b_fp": b.fingerprint,
            "d_fp": d.fingerprint,
        },
    )
    yield made
    runner.stop()
    live.stop()


def done_job(ops, client=None):
    client = client or ops.b
    n = client.submit(request([entry("talk.mp4", DATA)]))["n"]
    assert client.put(n, 0, DATA) == {"ok": True}
    assert client.call({"op": "jstart", "n": n}) == {"ok": True}
    wait_for(lambda: ops.js._load(n)["status"] == "done")
    return n


# sharing -----------------------------------------------------------------------------------------------------------
def test_with_sharing_off_every_job_op_is_refused_and_turning_it_on_needs_no_restart(ops):
    # bug: jobs accepted while off (AC1), the setting read once at start
    ShareSettings(ops.store).set_jobs(False)
    for header in (
        {"op": "jcheck", "needs": [], "bytes": 0, "files": 0},
        {"op": "jlist"},
        {"op": "jstart", "n": 1},
        {"op": "jcancel", "n": 1},
    ):
        assert ops.b.call(header) == {"ok": False, "error": "not shared"}
    assert ops.b.submit(request()) == {"ok": False, "error": "not shared"}
    assert ops.js._numbers() == []
    ShareSettings(ops.store).set_jobs(True)
    assert ops.b.submit(request())["ok"] is True
    ShareSettings(ops.store).set_jobs(False)
    assert ops.b.put(1, 0, b"")["error"] == "not shared"


def test_a_gateway_without_a_job_store_answers_not_shared(make_machine):
    # bug: the job ops crashing a gateway built without jobs (the default)
    a_store, a = make_machine("a")
    _, b = make_machine("b")
    Peers(a_store).add(
        Peer(
            name="b",
            fingerprint=b.fingerprint,
            address="127.0.0.1",
            port=0,
            proto=1,
            cert_pem=b.cert_pem.decode(),
        )
    )
    ShareSettings(a_store).set_jobs(True)
    gw = gateway.Gateway(a, Peers(a_store), {}, port=0, bind="127.0.0.1", emit=lambda _l: None, store=a_store)
    live = Live(gw)
    try:
        assert Client(live, a.fingerprint, b).call({"op": "jlist"}) == {"ok": False, "error": "not shared"}
    finally:
        live.stop()


def test_jcheck_tells_the_queue_and_refuses_what_this_machine_would_not_run(ops):
    # bug: jcheck optimistic where jsubmit would refuse (AC4)
    assert ops.b.call({"op": "jcheck", "needs": [[PLUGIN, "1.0"]], "bytes": 5, "files": 1}) == {
        "ok": True,
        "queued": 0,
        "running": False,
    }
    for needs, error in (
        ([["dev.dock.nope", "1"]], "missing plugin dev.dock.nope"),
        ([[PLUGIN, "9"]], f"plugin {PLUGIN} is 1.0 here"),
    ):
        assert ops.b.call({"op": "jcheck", "needs": needs, "bytes": 5, "files": 1}) == {
            "ok": False,
            "error": error,
        }
    assert (
        ops.b.call({"op": "jcheck", "needs": [], "bytes": jobs.MAX_INPUT_BYTES + 1, "files": 1})["error"]
        == "too big"
    )


# a whole job -------------------------------------------------------------------------------------------------------
def test_a_job_is_submitted_uploaded_started_run_and_listed_done_with_its_log(ops):
    # bug: a step of the protocol out of order or a job that does not run after the sender is gone (AC5)
    n = done_job(ops)
    (row,) = ops.b.listing()
    assert row["n"] == n and row["status"] == "done" and row["exit"] == 0 and row["label"] == "dub talk.mp4"
    head, data = ops.b.log(n)
    assert head["ok"] and head["status"] == "done" and data == b"dubbed\n"
    assert (ops.js.dir(n) / "in/talk.mp4").read_bytes() == DATA
    assert [line for line in ops.lines if "op=jput" in line and f"in={len(DATA)}" in line]


def test_a_job_too_big_or_with_a_manifest_over_the_limit_is_refused_before_any_bytes_are_sent(ops):
    # bug: refusal only after the upload (AC12); a manifest of any size read
    big = entry("a.bin", b"x")
    big["size"] = 2_200_000_000
    assert ops.b.submit(request([big])) == {"ok": False, "error": "too big"}
    assert ops.b.submit(request(), announce=jobs.MAX_FLOW * 8)["ok"] is False
    assert ops.b.submit(request(), announce=-1)["ok"] is False
    assert ops.js._numbers() == []


def test_a_wrong_hash_is_refused_and_nothing_is_left_on_disk(ops):
    # bug: a corrupted upload kept as the input (AC12)
    n = ops.b.submit(request([entry("talk.mp4", DATA)]))["n"]
    assert ops.b.put(n, 0, b"HELLO TALK") == {"ok": False, "error": "hash mismatch"}
    d = ops.js.dir(n)
    assert not (d / "in/talk.mp4").exists() and not [p for p in d.iterdir() if p.name.startswith(".part")]
    assert ops.b.call({"op": "jstart", "n": n}) == {"ok": False, "error": "missing files"}
    assert ops.b.put(n, 0, DATA) == {"ok": True}


@pytest.mark.parametrize("ops", [{"gateway": {"idle_seconds": 0.3}}], indirect=True)
def test_an_upload_that_stalls_is_cut_and_leaves_no_partial_file_and_nothing_queued(ops):
    # bug: a half upload holding its slot and its part file for ever (AC12)
    n = ops.b.submit(request([entry("talk.mp4", DATA)]))["n"]
    with ops.b.connect() as tls:
        wire.write_header(tls, {"op": "jput", "n": n, "index": 0})
        assert wire.read_header(tls) == {"ok": True, "size": len(DATA)}
        tls.sendall(DATA[:4])
        assert tls.recv(10) == b""  # the gateway closes the connection
    d = ops.js.dir(n)
    wait_for(lambda: not ops.js._active)
    assert not (d / "in/talk.mp4").exists() and not [p for p in d.iterdir() if p.name.startswith(".part")]
    assert ops.js.get(n, ops.b_fp)["status"] == "uploading"


@pytest.mark.parametrize(
    "ops", [{"gateway": {"min_weight_rate": 1e9, "weight_rate_grace": 0.1}}], indirect=True
)
def test_a_upload_that_drips_below_the_minimum_rate_is_cut(ops):
    # bug: the weight transfers' slow-reader cut not applying to uploads
    n = ops.b.submit(request([entry("talk.mp4", DATA)]))["n"]
    with ops.b.connect() as tls:
        wire.write_header(tls, {"op": "jput", "n": n, "index": 0})
        wire.read_header(tls)
        tls.sendall(DATA[:2])
        time.sleep(0.3)
        tls.sendall(DATA[2:4])
        time.sleep(0.3)
        with pytest.raises((wire.MeshError, OSError, EOFError)):
            tls.sendall(DATA[4:])
            wire.read_header(tls)
    wait_for(lambda: not ops.js._active)
    assert not (ops.js.dir(n) / "in/talk.mp4").exists()


def test_upload_to_a_job_that_is_not_uploading_or_with_a_bad_index_is_refused_before_bytes(ops):
    # bug: bytes accepted for a queued job (overwriting its input while it waits)
    n = done_job(ops)
    assert ops.b.put(n, 0, DATA)["error"] == "not uploading"
    m = ops.b.submit(request([entry("talk.mp4", DATA)]))["n"]
    assert ops.b.put(m, 5, DATA)["ok"] is False and ops.b.put(m, "0", DATA)["ok"] is False


# ownership ---------------------------------------------------------------------------------------------------------
def test_another_paired_peer_cannot_see_log_cancel_remove_upload_to_or_start_a_job_it_did_not_send(ops):
    # bug: a job reachable by number from any paired machine (AC9)
    mine = ops.b.submit(request([entry("talk.mp4", DATA)]))["n"]
    assert ops.d.listing() == []
    gone = {"ok": False, "error": "no such job"}
    for header in (
        {"op": "jlog", "n": mine, "offset": 0},
        {"op": "jcancel", "n": mine},
        {"op": "jrm", "n": mine},
        {"op": "jstart", "n": mine},
    ):
        assert ops.d.call(header) == gone
    assert ops.d.put(mine, 0, DATA) == gone
    assert ops.d.call({"op": "jlog", "n": 99, "offset": 0}) == gone  # same answer as a number nobody has
    assert ops.b.listing()[0]["status"] == "uploading"


def test_an_unpaired_machine_gets_no_answer_to_a_job_op(ops):
    # bug: job ops answered before the pin check
    with pytest.raises(Exception):  # noqa: B017  the pinned handshake fails before any reply
        ops.c.call({"op": "jlist"})
    assert ops.js._numbers() == []


@pytest.mark.parametrize(
    "header",
    [
        {"op": "jlog", "n": "1", "offset": 0},
        {"op": "jlog", "n": 0, "offset": 0},
        {"op": "jlog", "n": True, "offset": 0},
        {"op": "jlog", "n": 1, "offset": -1},
        {"op": "jlog", "n": 1, "offset": "0"},
        {"op": "jcancel", "n": None},
        {"op": "jrm", "n": 1.5},
        {"op": "jcheck", "needs": "x", "bytes": 0, "files": 0},
        {"op": "jcheck", "needs": [], "bytes": -1, "files": 0},
        {"op": "jput", "n": 1},
    ],
)
def test_malformed_job_requests_are_refused_with_a_reason(ops, header):
    # bug: a type or range not checked (a negative offset, a bool as a number)
    reply = ops.b.call(header)
    assert reply["ok"] is False and reply["error"] in ("bad request", "no such job")


# transfers ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("ops", [{"gateway": {"max_weight_transfers": 1}}], indirect=True)
def test_uploads_and_log_reads_count_against_the_transfer_cap_and_free_their_slot(ops):
    # bug: job transfers outside the caps (NFR6), or a slot never given back
    n = ops.b.submit(request([entry("talk.mp4", DATA)]))["n"]
    with ops.b.connect() as hold:
        wire.write_header(hold, {"op": "jput", "n": n, "index": 0})
        assert wire.read_header(hold)["ok"] is True
        assert ops.d.call({"op": "jlist"})["ok"] is True  # not a transfer
        other = ops.d.submit(request([entry("x", b"1")]))["n"]
        assert ops.d.put(other, 0, b"1") == {"ok": False, "error": "busy"}
        assert ops.b.log(n)[0] == {"ok": False, "error": "busy"}
    wait_for(lambda: ops.d.put(other, 0, b"1") == {"ok": True})


@pytest.mark.parametrize("ops", [{"gateway": {"max_weight_transfers": 1}}], indirect=True)
def test_a_cold_jouts_takes_a_transfer_slot_but_a_worked_out_list_does_not(ops):
    # bug: many first jouts (each hashing in a thread for minutes) exhausting the thread pool, outside the cap
    n = done_job(ops)
    wait_for(lambda: ops.js._load(n).get("outs") is not None)
    other = ops.d.submit(request([entry("x", b"1")]))["n"]
    with ops.d.connect() as hold:
        wire.write_header(hold, {"op": "jput", "n": other, "index": 0})
        assert wire.read_header(hold)["ok"] is True
        assert ops.b.call({"op": "jouts", "n": n})["ok"] is True  # already worked out: nothing to wait for
        ops.js._update(n, outs=None)
        assert ops.b.call({"op": "jouts", "n": n}) == {"ok": False, "error": "busy"}
    wait_for(lambda: ops.b.call({"op": "jouts", "n": n})["ok"] is True)
    wait_for(lambda: ops.d.put(other, 0, b"1") == {"ok": True})  # the slot was given back


def test_log_reads_return_from_an_offset_with_the_status_and_at_most_one_mebibyte(ops):
    # bug: an offset ignored, a whole large log in one reply, an offset past the end failing
    n = ops.b.submit(request())["n"]
    log = ops.js.dir(n) / "log"
    log.write_bytes(b"0123456789")
    assert ops.b.log(n, 4) == ({"ok": True, "size": 6, "status": "uploading"}, b"456789")
    assert ops.b.log(n, 10)[0]["size"] == 0 and ops.b.log(n, 99)[0]["size"] == 0
    log.write_bytes(b"x" * (jobs.LOG_CHUNK + 5))
    assert ops.b.log(n)[0]["size"] == jobs.LOG_CHUNK
    assert ops.b.log(n, jobs.LOG_CHUNK)[1] == b"x" * 5


def test_a_log_that_is_a_link_is_not_followed(ops, tmp_path):
    # bug: a plugin planting a symlink as the log to read a peer file through jlog
    secret = tmp_path / "secret"
    secret.write_text("private")
    n = ops.b.submit(request())["n"]
    os.symlink(secret, ops.js.dir(n) / "log")
    head, data = ops.b.log(n)
    assert data == b"" and b"private" not in data


# cancel and remove -------------------------------------------------------------------------------------------------
def test_cancel_removes_a_queued_job_and_remove_deletes_a_finished_one(ops):
    # bug: a cancelled job that still runs; a removed job that stays
    n = ops.b.submit(request())["n"]
    assert ops.b.call({"op": "jcancel", "n": n}) == {"ok": True, "status": "cancelled"}
    done = done_job(ops)
    assert ops.b.call({"op": "jrm", "n": done}) == {"ok": True}
    assert not ops.js.dir(done).exists()
    assert [r["n"] for r in ops.b.listing()] == [n]


@pytest.mark.parametrize("ops", [{"sleeper": True}], indirect=True)
def test_cancelling_a_running_job_stops_its_process_within_ten_seconds(ops):
    # bug: cancel acknowledged while the job keeps the machine busy (AC8)
    n = ops.b.submit(request([entry("talk.mp4", DATA)]))["n"]
    ops.b.put(n, 0, DATA)
    ops.b.call({"op": "jstart", "n": n})
    wait_for(lambda: ops.js._load(n)["status"] == "running" and ops.js._load(n)["pid"])
    assert ops.b.call({"op": "jrm", "n": n}) == {"ok": False, "error": "running"}
    assert ops.b.call({"op": "jcancel", "n": n}) == {"ok": True, "status": "running"}
    wait_for(lambda: ops.b.listing()[0]["status"] == "cancelled", 10)
