"""list_jobs, follow_log, cancel and remove for jobs sent to live gateways."""

import socket
import threading
import time

import pytest
from hostkit.mesh import jobclient
from hostkit.mesh.jobclient import JobError, Record, Sent

from jobdata import make_job, wait_for


def blocking_spawn(go, lines=("first\n",)):
    """A job that logs `lines`, waits for `go`, then logs "last" and succeeds."""

    def spawn(argv, cwd, log, on_start, **_kw):
        import os

        on_start(os.getpid(), None)
        with open(log, "w") as f:
            f.write("".join(lines))
            f.flush()
            go.wait(10)
            f.write("last\n")
        return 0

    return spawn


def send(rig, tmp_path, name="bee", **kw):
    return jobclient.send(rig.store, make_job(tmp_path, **kw), rig.peer(name), out_dir=tmp_path)


def test_list_shows_a_finished_job_with_its_exit_and_remembers_it(rig, tmp_path):
    # bug: the list showing the state from the sent record instead of asking the peer (AC5)
    host = rig.host("bee")
    job_id = send(rig, tmp_path)
    wait_for(lambda: host.js._load(int(job_id[4:]))["status"] == "done")
    [row] = jobclient.list_jobs(rig.store)
    assert (row.id, row.status, row.exit, row.note) == (job_id, "done", 0, None)
    last = Sent(rig.store).list()[0].last
    assert last is not None and last["status"] == "done"


def test_unreachable_machines_give_the_last_known_state_within_the_deadline(rig, tmp_path):
    # bug: dock jobs waits for each dead machine in turn, or drops the jobs it cannot refresh (AC13)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        closed = s.getsockname()[1]
    hung = socket.socket()
    hung.bind(("127.0.0.1", 0))
    hung.listen()
    for name, port in (("gone1", closed), ("gone2", closed), ("hung", hung.getsockname()[1])):
        _, ident_ = rig.make_machine(name)
        rig.pair(name, port, ident_)
        Sent(rig.store).add(
            Record(ident_.fingerprint, name, 4, "dub", "/o", 1.0, {"status": "running", "n": 4})
        )
    started = time.monotonic()
    try:
        rows = jobclient.list_jobs(rig.store, deadline=1.0)
    finally:
        hung.close()
    assert time.monotonic() - started < 3.0
    assert sorted((r.id, r.status) for r in rows) == [
        ("gone1-4", "running"),
        ("gone2-4", "running"),
        ("hung-4", "running"),
    ]
    assert all(r.note for r in rows)


def test_a_log_is_followed_while_the_job_runs_and_ends_when_it_finishes(rig, tmp_path):
    # bug: --follow printing only at the end, or never ending (AC13)
    go = threading.Event()
    rig.host("bee", spawn=blocking_spawn(go))
    job_id = send(rig, tmp_path)
    got, done = bytearray(), threading.Event()

    def follow():
        jobclient.follow_log(rig.store, job_id, got.extend, follow=True, cancelled=lambda: False, poll=0.05)
        done.set()

    threading.Thread(target=follow, daemon=True).start()
    wait_for(lambda: b"first\n" in got)
    assert not done.is_set()  # streamed while the job still runs
    go.set()
    assert done.wait(10)
    assert bytes(got) == b"first\nlast\n"


def test_cancel_stops_a_queued_job_and_remove_refuses_a_running_one(rig, tmp_path):
    # bug: a cancelled job still run later; a running job's folder deleted under it (AC8)
    go = threading.Event()
    host = rig.host("bee", spawn=blocking_spawn(go))
    first = send(rig, tmp_path)
    wait_for(lambda: host.js._load(int(first[4:]))["status"] == "running")
    second = send(rig, tmp_path, data=b"second")
    assert jobclient.cancel(rig.store, second) == "cancelled"
    with pytest.raises(JobError, match="running"):
        jobclient.remove(rig.store, first)
    jobclient.remove(rig.store, second)
    assert [r.n for r in Sent(rig.store).list()] == [int(first[4:])]
    assert host.js._load(int(second[4:])) is None
    go.set()
