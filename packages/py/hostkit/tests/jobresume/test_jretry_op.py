"""The `jretry` op over the real gateway, and `jobclient.retry` against it."""

import os
import socket
from pathlib import Path

import pytest
from hostkit.mesh import forward, gateway, jobclient, tlsctx, wire
from hostkit.mesh.jobclient import JobError
from hostkit.mesh.jobs import JobRunner, JobStore, jobs_root
from hostkit.mesh.peers import Peer, Peers
from hostkit.mesh.share import ShareSettings
from meshinfo.test_info_op import Live

from jobdata import INSTALLED, body, entry, make_job, request, wait_for

DATA = b"hello talk"


class Spawn:
    """Fails the first time and writes a file named for the attempt each time; later attempts succeed."""

    def __init__(self):
        self.calls = 0

    def __call__(self, argv, cwd, log, on_start, **kw):
        self.calls += 1
        on_start(os.getpid(), None)
        (Path(cwd) / f"attempt{self.calls}.txt").write_text(str(self.calls))
        return 1 if self.calls == 1 else 0


class Client:
    def __init__(self, live, server_fp, ident):
        self.live, self.server_fp, self.ident = live, server_fp, ident

    def call(self, header):
        sock = socket.create_connection(("127.0.0.1", self.live.gw.port), 5)
        tls, _ = tlsctx.client_handshake(tlsctx.client_ctx(self.ident), sock, self.server_fp)
        tls.settimeout(5)
        with tls:
            wire.write_header(tls, header)
            return wire.read_header(tls)

    def submit(self, req):
        raw = body(req)
        sock = socket.create_connection(("127.0.0.1", self.live.gw.port), 5)
        tls, _ = tlsctx.client_handshake(tlsctx.client_ctx(self.ident), sock, self.server_fp)
        tls.settimeout(5)
        with tls:
            wire.write_header(tls, {"op": "jsubmit", "size": len(raw)})
            wire.read_header(tls)
            tls.sendall(raw)
            return wire.read_header(tls)["n"]


@pytest.fixture
def host(make_machine, tmp_path):
    a_store, a = make_machine("a")
    _, b = make_machine("b")
    _, d = make_machine("d")
    for other in (b, d):
        Peers(a_store).add(
            Peer(
                name=other.name, fingerprint=other.fingerprint, address="127.0.0.1", port=0, proto=1,
                cert_pem=other.cert_pem.decode(),
            )
        )  # fmt: skip
    js = JobStore(jobs_root(a_store), installed=lambda: dict(INSTALLED))
    spawn = Spawn()
    runner = JobRunner(js, "/bin/dock", spawn=spawn, poll=0.05)
    runner.start()
    ShareSettings(a_store).set_jobs(True)
    gw = gateway.Gateway(
        a, Peers(a_store), {}, port=0, bind="127.0.0.1", emit=lambda _l: None, store=a_store, jobstore=js,
        job_runner=runner,
    )  # fmt: skip
    live = Live(gw)
    made = type(
        "H", (), {"js": js, "spawn": spawn, "store": a_store, "b": Client(live, a.fingerprint, b),
                  "d": Client(live, a.fingerprint, d), "b_fp": b.fingerprint, "live": live},
    )  # fmt: skip
    yield made
    runner.stop()
    live.stop()


def failed_job(host):
    n = host.b.submit(request([entry("talk.mp4", DATA)]))
    host.js.put(n, host.b_fp, 0, [DATA])
    assert host.b.call({"op": "jstart", "n": n}) == {"ok": True}
    wait_for(lambda: host.js._load(n)["status"] == "failed")
    return n


def test_jretry_requeues_the_callers_own_failed_job_and_it_runs_again(host):
    # bug: the op answers but nothing wakes the runner, the job gets a new number, or its mode is not reported
    n = failed_job(host)
    assert host.b.call({"op": "jretry", "n": n, "fresh": False}) == {
        "ok": True,
        "status": "queued",
        "mode": "command",
    }
    wait_for(lambda: host.js._load(n)["status"] == "done")
    assert host.spawn.calls == 2 and host.js._numbers() == [n]
    rels = sorted(o["rel"] for o in host.js.outputs(n, host.b_fp))
    assert rels == ["attempt1.txt", "attempt2.txt"]  # the failed attempt's files are still outputs (AC9)


@pytest.mark.parametrize(
    "header",
    [
        {"n": 0}, {"n": True}, {"n": "1"}, {"n": 1.0}, {"n": 1, "fresh": "yes"}, {"n": 1, "fresh": 1},
        {"n": 1, "fresh": None}, {"n": 1, "run": "20260101T000000Z-aaaaaaaa"},
    ],
)  # fmt: skip
def test_jretry_takes_only_a_number_and_a_strict_bool_and_nothing_else_from_the_request(host, header):
    # bug: a loose "fresh" (a string or 1) is taken as true, or a run name from the request reaches the job record
    n = failed_job(host)
    sent = {**header, "n": n} if type(header["n"]) is int and header["n"] == 1 else dict(header)
    answer = host.b.call({"op": "jretry", **sent})
    if set(header) == {"n", "run"}:  # an extra key is ignored, never used
        assert answer["ok"] is True
        wait_for(lambda: host.js._load(n)["status"] == "done")
        assert "20260101T000000Z-aaaaaaaa" not in str(host.js._load(n))
    else:
        assert answer == {"ok": False, "error": "bad request"}
        assert host.js._load(n)["status"] == "failed"


def test_jretry_answers_another_sender_exactly_as_for_a_job_nobody_has(host):
    # bug: a sender can tell that a job number exists, or retry it (NFR2)
    n = failed_job(host)
    other = host.d.call({"op": "jretry", "n": n, "fresh": False})
    nobody = host.d.call({"op": "jretry", "n": n + 50, "fresh": False})
    assert other == nobody == {"ok": False, "error": "no such job"}
    assert host.js._load(n)["status"] == "failed"
    host.js._update(n, status="running")
    assert host.b.call({"op": "jretry", "n": n, "fresh": False}) == {"ok": False, "error": "job is running"}


def test_jretry_is_off_while_job_sharing_is_off(host):
    # bug: a peer can requeue jobs on a machine that stopped sharing jobs
    n = failed_job(host)
    ShareSettings(host.store).set_jobs(False)
    assert host.b.call({"op": "jretry", "n": n, "fresh": False}) == {"ok": False, "error": "not shared"}
    assert host.js._load(n)["status"] == "failed"


def test_the_client_retries_a_sent_job_and_maps_an_old_peer_to_a_clear_message(rig, tmp_path, monkeypatch):
    # bug: the sent record still says failed after a retry, or an old peer's "unknown op" is shown raw (AC12)
    bee = rig.host("bee", spawn=Spawn())
    job_id = jobclient.send(rig.store, make_job(tmp_path), rig.peer("bee"), out_dir=tmp_path)
    n = int(job_id.rsplit("-", 1)[1])
    wait_for(lambda: bee.js._load(n)["status"] == "failed")
    record = jobclient.Sent(rig.store).list()[0]
    old = {"n": n, "status": "failed", "started": 1.0, "ended": 2.0, "exit": 1, "error": "exit 1"}
    jobclient.Sent(rig.store).update([(record.peer_fp, n, old)])
    assert jobclient.retry(rig.store, job_id, fresh=False) == "command"
    last = jobclient.Sent(rig.store).list()[0].last
    expected = {"n": n, "status": "queued", "started": None, "ended": None, "exit": None, "error": None}
    assert last == expected  # nothing of the earlier attempt's outcome is shown for the queued job
    wait_for(lambda: bee.js._load(n)["status"] == "done")
    asked = []
    real = forward.ask

    def ask(me, peer, req, deadline=None):
        asked.append(req)
        if req["op"] == "jretry":
            return {"ok": False, "error": "unknown op"}
        return real(me, peer, req, deadline)

    monkeypatch.setattr(forward, "ask", ask)
    with pytest.raises(JobError, match=r"^bee doesn't support retrying jobs; update dock there$"):
        jobclient.retry(rig.store, job_id, fresh=True)
    assert asked[-1] == {"op": "jretry", "n": n, "fresh": True}
