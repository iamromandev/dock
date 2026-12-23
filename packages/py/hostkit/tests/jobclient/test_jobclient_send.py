"""send, follow_log, cancel, remove, choose_peer and the sent records: failures, cleanup order, retries, races."""

import errno
import socket
import stat
import subprocess
import sys
import threading
import time

import pytest
from hostkit.mesh import forward, jobclient
from hostkit.mesh import identity as ident
from hostkit.mesh.jobclient import JobError, Record, Sent
from hostkit.mesh.peers import Peers

from jobdata import ARG0, PLUGIN, make_job, wait_for
from jobrig import blocking_spawn, finished, writing_spawn


def number(job_id: str) -> int:
    return int(job_id.rsplit("-", 1)[1])


def test_a_file_that_vanishes_before_its_upload_is_a_local_error_and_leaves_nothing(rig, tmp_path):
    # bug: "can't talk to bee: No such file" for a file this machine could not read
    host = rig.host("bee")
    job = make_job(tmp_path)
    job.files[0].path.unlink()
    with pytest.raises(JobError, match=r"can't read talk\.mp4") as e:
        jobclient.send(rig.store, job, rig.peer("bee"), out_dir=tmp_path)
    assert "can't talk" not in str(e.value)
    assert host.js._numbers() == [] and Sent(rig.store).list() == []


def test_a_file_changed_after_it_was_hashed_is_refused_by_the_peer_and_cleaned_up(rig, tmp_path):
    # bug: a file altered between build_job and upload accepted, or reported as a network failure
    host = rig.host("bee")
    job = make_job(tmp_path, data=b"hello talk")
    job.files[0].path.write_bytes(b"HELLO TALK")
    with pytest.raises(JobError, match="bee refused: hash mismatch") as e:
        jobclient.send(rig.store, job, rig.peer("bee"), out_dir=tmp_path)
    assert "can't talk" not in str(e.value)
    assert host.js._numbers() == [] and Sent(rig.store).list() == []


def test_a_damaged_sent_file_fails_before_anything_is_uploaded(rig, tmp_path, monkeypatch):
    # bug: a whole upload done, and a job started, before the record of it cannot be written
    host = rig.host("bee")
    Sent(rig.store).path.write_text("{not json")
    monkeypatch.setattr(jobclient, "_submit", lambda *a: pytest.fail("the upload began"))
    with pytest.raises(JobError, match="damaged"):
        jobclient.send(rig.store, make_job(tmp_path), rig.peer("bee"), out_dir=tmp_path)
    assert host.js._numbers() == []


def test_when_the_record_cannot_be_written_the_started_job_is_cancelled_then_removed(
    rig, tmp_path, monkeypatch
):
    # bug: a job already started on the peer left running (or its removal refused) after the sender gave up
    host = rig.host("bee")
    host.runner.stop()  # nothing claims the job: it stays queued
    asked = []
    real = forward.ask
    monkeypatch.setattr(
        forward,
        "ask",
        lambda me, p, req, deadline=None: (asked.append(req["op"]), real(me, p, req, deadline))[1],
    )
    # only this machine's record file fails: the peer's own job store shares ident.write_atomic
    monkeypatch.setattr(
        Sent, "_write", lambda self, records: (_ for _ in ()).throw(OSError(errno.ENOSPC, "disk full"))
    )
    with pytest.raises(JobError, match=r"can't save .*sent\.json: disk full"):
        jobclient.send(rig.store, make_job(tmp_path), rig.peer("bee"), out_dir=tmp_path)
    assert asked == ["jstart", "jcancel", "jrm"]
    assert host.js._numbers() == []


@pytest.mark.parametrize("how", ["add", "update", "remove", "list"])
def test_a_sent_file_that_cannot_be_saved_or_read_is_a_job_error_not_an_oserror(rig, monkeypatch, how):
    # bug: a raw OSError (full or read-only disk) escaping cancel, remove and send past their JobError contract
    sent = Sent(rig.store)
    record = Record("fp1", "bee", 1, "dub", "/o", 1.0, None)
    if how == "list":
        sent.path.mkdir()  # a folder where the file should be: it can't be read
        with pytest.raises(JobError, match="can't read"):
            sent.list()
        return
    monkeypatch.setattr(
        ident, "write_atomic", lambda *a: (_ for _ in ()).throw(OSError(errno.EROFS, "read-only"))
    )
    call = {
        "add": lambda: sent.add(record),
        "update": lambda: sent.update([("fp1", 1, {"status": "done"})]),
        "remove": lambda: sent.remove("fp1", 1),
    }[how]
    with pytest.raises(JobError, match="can't save"):
        call()


def test_a_peer_with_no_free_transfer_slot_is_retried_for_a_while(rig, tmp_path, monkeypatch):
    # bug: an upload failing "busy" because another transfer was finishing a moment longer
    monkeypatch.setattr(jobclient, "BUSY_WAIT", 0.05)
    monkeypatch.setattr(jobclient, "BUSY_TRIES", 60)
    host = rig.host("bee")
    slots = host.live.gw.max_weight_transfers
    host.live.gw.max_weight_transfers = 0
    threading.Timer(0.3, lambda: setattr(host.live.gw, "max_weight_transfers", slots)).start()
    job_id = jobclient.send(rig.store, make_job(tmp_path), rig.peer("bee"), out_dir=tmp_path)
    assert host.js._load(number(job_id)) is not None


def test_a_record_for_the_same_job_is_replaced_not_doubled(rig):
    # bug: two lines for one job after a number is reused or a record added twice
    sent = Sent(rig.store)
    sent.add(Record("fp1", "bee", 3, "old", "/o", 1.0, None))
    sent.add(Record("fp1", "bee", 3, "new", "/o", 2.0, None))
    sent.add(Record("fp2", "bee", 3, "other peer", "/o", 2.0, None))
    assert sorted((r.peer_fp, r.label) for r in sent.list()) == [("fp1", "new"), ("fp2", "other peer")]


def test_the_output_folder_is_stored_as_an_absolute_path(rig, tmp_path, monkeypatch):
    # bug: a relative --out stored, so `jobs get` later writes below whatever the current folder is
    rig.host("bee")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "rel").mkdir()
    jobclient.send(rig.store, make_job(tmp_path), rig.peer("bee"), out_dir="rel")
    assert Sent(rig.store).list()[0].out_dir == str(tmp_path / "rel")


def test_threads_writing_the_sent_file_at_once_lose_nothing(rig):
    # bug: two writers reading the same old list and the second write dropping the first's record
    def add(group):
        for i in range(10):
            Sent(rig.store).add(Record(f"fp{group}", "bee", i + 1, "x", "/o", 1.0, None))

    threads = [threading.Thread(target=add, args=(g,)) for g in range(6)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert len(Sent(rig.store).list()) == 60
    assert stat.S_IMODE(Sent(rig.store).path.stat().st_mode) == 0o600


def test_processes_writing_the_sent_file_at_once_lose_nothing(rig):
    # bug: the lock only holding between threads, so two `dock jobs send` at once lose a record
    code = (
        "import sys\nfrom pathlib import Path\nfrom hostkit.store import Store\n"
        "from hostkit.mesh.jobclient import Record, Sent\n"
        "s = Store(Path(sys.argv[1]), notice=lambda m: None)\n"
        "for i in range(15):\n    Sent(s).add(Record('fp' + sys.argv[2], 'bee', i + 1, 'x', '/o', 1.0, None))\n"
    )
    procs = [subprocess.Popen([sys.executable, "-c", code, str(rig.store.home), g]) for g in "ab"]
    assert [p.wait(60) for p in procs] == [0, 0]
    Sent(rig.store).add(Record("fpc", "bee", 1, "x", "/o", 1.0, None))
    assert len(Sent(rig.store).list()) == 31
    assert stat.S_IMODE(Sent(rig.store).path.stat().st_mode) == 0o600


def sleeper(argv, cwd, log, on_start, **_kw):
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    on_start(proc.pid, None)
    return proc.wait()


def test_cancelling_a_running_job_from_the_client_stops_it(rig, tmp_path):
    # bug: cancel of a running job accepted but the job keeps running (AC8)
    host = rig.host("bee", spawn=sleeper)
    job_id = jobclient.send(rig.store, make_job(tmp_path), rig.peer("bee"), out_dir=tmp_path)
    wait_for(lambda: host.js._load(number(job_id))["pid"])
    assert jobclient.cancel(rig.store, job_id) == "running"
    wait_for(lambda: jobclient.list_jobs(rig.store)[0].status == "cancelled", 20)


def test_without_follow_the_log_ends_where_it_is_now_even_while_the_job_runs(rig, tmp_path):
    # bug: a plain `jobs log` of a running job blocking until it ends
    go = threading.Event()
    host = rig.host("bee", spawn=blocking_spawn(go))
    job_id = jobclient.send(rig.store, make_job(tmp_path), rig.peer("bee"), out_dir=tmp_path)
    wait_for(lambda: host.js._load(number(job_id))["status"] == "running")
    got = bytearray()
    try:
        wait_for(lambda: (host.js.dir(number(job_id)) / "log").exists())
        assert jobclient.follow_log(rig.store, job_id, got.extend, follow=False) == 6
        assert bytes(got) == b"first\n"
    finally:
        go.set()


def test_a_log_over_many_pieces_arrives_without_gaps_or_repeats(rig, tmp_path, monkeypatch):
    # bug: an offset off by one between pieces dropping or doubling bytes at each join
    from hostkit.mesh import jobops

    monkeypatch.setattr(jobops, "LOG_CHUNK", 7)
    text = "".join(f"line {i}\n" for i in range(60)).encode()
    host = rig.host("bee", spawn=writing_spawn({}, log=text))
    job_id, _n, _out = finished(rig, tmp_path, host)
    got = bytearray()
    assert jobclient.follow_log(rig.store, job_id, got.extend, follow=False) == len(text)
    assert bytes(got) == text


def test_a_job_deleted_while_followed_ends_the_follow_with_an_error(rig, tmp_path):
    # bug: --follow looping for ever after the peer dropped the job
    import shutil

    go = threading.Event()
    host = rig.host("bee", spawn=blocking_spawn(go))
    job_id = jobclient.send(rig.store, make_job(tmp_path), rig.peer("bee"), out_dir=tmp_path)
    got, result = bytearray(), []

    def follow():
        try:
            jobclient.follow_log(rig.store, job_id, got.extend, follow=True, poll=0.05)
        except JobError as e:
            result.append(str(e))

    t = threading.Thread(target=follow, daemon=True)
    t.start()
    try:
        wait_for(lambda: b"first" in got)
        shutil.rmtree(host.js.dir(number(job_id)))
        t.join(10)
        assert result and "no longer has that job" in result[0]
    finally:
        go.set()


def test_a_busy_peer_is_retried_while_following(rig, tmp_path):
    # bug: --follow dying on the first "busy" or dropped connection of a long job
    host = rig.host("bee")
    job_id, _n, _out = finished(rig, tmp_path, host)
    slots = host.live.gw.max_weight_transfers
    host.live.gw.max_weight_transfers = 0
    threading.Timer(0.4, lambda: setattr(host.live.gw, "max_weight_transfers", slots)).start()
    got = bytearray()
    jobclient.follow_log(rig.store, job_id, got.extend, follow=True, retry_for=10, backoff=0.05, poll=0.05)
    assert bytes(got) == b"dubbed\n"


@pytest.mark.parametrize("follow", [False, True])
def test_a_peer_that_stays_busy_ends_the_log_with_an_error(rig, tmp_path, follow):
    # bug: retrying for ever, or without follow retrying at all
    host = rig.host("bee")
    job_id, _n, _out = finished(rig, tmp_path, host)
    host.live.gw.max_weight_transfers = 0
    started = time.monotonic()
    with pytest.raises(JobError, match="busy"):
        jobclient.follow_log(
            rig.store, job_id, lambda _b: None, follow=follow, retry_for=0.3, backoff=0.05, poll=0.05
        )
    assert time.monotonic() - started < 3


def damage_peers(rig):
    Peers(rig.store).path.write_text("{")


def damage_identity(rig):
    (ident.mesh_dir(rig.store) / "cert.pem").unlink()


@pytest.mark.parametrize(
    ("damage", "call"),
    [
        (damage_peers, lambda r, j: jobclient.choose_peer(r.store, j)),
        (damage_peers, lambda r, j: jobclient.list_jobs(r.store)),
        (damage_peers, lambda r, j: jobclient.follow_log(r.store, "bee-1", lambda b: None, follow=False)),
        (damage_peers, lambda r, j: jobclient.cancel(r.store, "bee-1")),
        (damage_identity, lambda r, j: jobclient.choose_peer(r.store, j)),
        (damage_identity, lambda r, j: jobclient.send(r.store, j, r.peer("bee"), out_dir=".")),
    ],
    ids=["choose", "list", "log", "cancel", "identity choose", "identity send"],
)
def test_a_damaged_peers_or_identity_file_is_a_job_error(rig, tmp_path, damage, call):
    # bug: MeshError escaping where the contract says every failure is a JobError
    host = rig.host("bee")
    job = make_job(tmp_path)
    Sent(rig.store).add(Record(host.fp, "bee", 1, "dub", "/o", 1.0, None))
    peer = rig.peer("bee")
    rig.peer = lambda name: peer
    damage(rig)
    with pytest.raises(JobError):
        call(rig, job)


def test_too_many_or_too_long_arguments_are_refused_before_hashing(tmp_path, monkeypatch):
    # bug: a command line the peer refuses only after a whole upload
    monkeypatch.setattr(jobclient, "_digest", lambda p: pytest.fail("hashed"))
    here = dict(cwd=tmp_path, in_dir=tmp_path, out_dir=tmp_path, in_given=False, needs=[(PLUGIN, "1.0")])
    with pytest.raises(JobError, match="too many arguments"):
        jobclient.build_job([ARG0, *["a"] * 300], **here)
    with pytest.raises(JobError, match="argument is too long"):
        jobclient.build_job([ARG0, "x" * 5000], **here)


def test_an_input_over_2_gib_is_refused_before_any_hashing(tmp_path, monkeypatch):
    # bug: hashing 2.1 GB before telling the user it is over the limit (AC12)
    big = tmp_path / "big.mov"
    with big.open("wb") as f:
        f.truncate(int(2.1 * 1024**3))
    monkeypatch.setattr(jobclient, "_digest", lambda p: pytest.fail("hashed"))
    with pytest.raises(JobError, match=r"over the limit of 2\.00 GiB"):
        jobclient.build_job(
            [ARG0, "run", str(big)],
            cwd=tmp_path,
            in_dir=tmp_path,
            out_dir=tmp_path / "o",
            in_given=False,
            needs=[(PLUGIN, "1.0")],
        )


def test_remove_force_forgets_a_job_whose_peer_cannot_be_reached(rig):
    # bug: a record that can never be deleted because its machine is gone
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        closed = s.getsockname()[1]
    _, ident_ = rig.make_machine("gone")
    rig.pair("gone", closed, ident_)
    Sent(rig.store).add(Record(ident_.fingerprint, "gone", 4, "dub", "/o", 1.0, None))
    with pytest.raises(JobError, match="can't talk to gone"):
        jobclient.remove(rig.store, "gone-4")
    assert len(Sent(rig.store).list()) == 1
    jobclient.remove(rig.store, "gone-4", force=True)
    assert Sent(rig.store).list() == []


NO_INFO = dict.fromkeys(
    ("gpu_kind", "gpu_name", "gpu_mb", "mem_total", "mem_avail", "cpus", "os", "arch", "dock"), None
)


@pytest.mark.parametrize(
    ("machines", "winner"),
    [
        ({"a": ("none", 4, 0.01), "b": ("none", 8, 0.01)}, "b"),  # more free memory
        ({"a": ("none", 8, 0.05), "b": ("none", 8, 0.01)}, "b"),  # then the shorter round trip
        ({"a": ("none", 8, 0.01), "b": ("none", 8, 0.01)}, "a"),  # then the name
        ({"a": (None, None, 0.01), "b": ("none", None, 0.5)}, "b"),  # an unknown GPU ranks after "none"
        ({"a": ("cuda", None, 0.01), "b": ("cuda", 1000, 0.5)}, "b"),  # unknown memory ranks last
        ({"a": ("cuda", 8, 0.01), "b": "no info"}, "a"),  # a machine with no details at all
    ],
    ids=["memory", "rtt", "name", "unknown gpu", "unknown memory", "info none"],
)
def test_equally_loaded_machines_are_ranked_by_gpu_memory_round_trip_then_name(
    rig, tmp_path, machines, winner
):
    # bug: a tie broken by dictionary order, or an unknown value ranking as the best
    for name in machines:
        rig.pair(name, 1, rig.make_machine(f"x{name}")[1])

    def info(me, p):
        spec = machines[p.name]
        if spec == "no info":
            return None, None, 0.01
        gpu, mem, rtt = spec
        return forward.Info(**{**NO_INFO, "gpu_kind": gpu, "mem_avail": mem}, servers={}), [], rtt

    peer, _notes = jobclient.choose_peer(
        rig.store,
        make_job(tmp_path),
        check=lambda me, p, job, deadline: ({"ok": True, "queued": 0, "running": False}, None),
        info=info,
    )
    assert peer.name == winner
