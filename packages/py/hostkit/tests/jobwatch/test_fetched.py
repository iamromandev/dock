"""The fetched mark of a sent job and the `reach` of a listed row."""

import json
import socket

from hostkit.mesh import jobclient
from hostkit.mesh.jobclient import Record, Sent
from hostkit.mesh.peers import Peers

from jobdata import make_job, wait_for
from jobrig import finished


def failing_spawn(argv, cwd, log, on_start, **_kw):
    import os

    on_start(os.getpid(), None)
    return 1


def test_a_sent_json_without_fetched_loads_with_none(rig):
    # bug: a record file written before this feature fails to load, or gets a made-up mark (AC13)
    sent = Sent(rig.store)
    sent.path.write_text(
        json.dumps(
            [{"peer_fp": "fp", "peer_name": "bee", "n": 3, "label": "x", "out_dir": "/o", "sent": 1.0}]
        )
    )
    assert [r.fetched for r in sent.list()] == [None]


def test_get_outputs_marks_the_job_fetched_and_the_row_and_lookup_show_it(rig, tmp_path):
    # bug: the mark is not saved after a fetch, or only the record has it (AC12)
    host = rig.host("bee")
    job_id, _n, _out = finished(rig, tmp_path, host)
    assert jobclient.fetched_at(rig.store, job_id) is None
    jobclient.get_outputs(rig.store, job_id)
    mark = jobclient.fetched_at(rig.store, job_id)
    assert mark is not None and mark > 0
    [row] = jobclient.list_jobs(rig.store)
    assert row.fetched == mark


def test_a_failed_fetch_leaves_the_job_unmarked(rig, tmp_path):
    # bug: the mark is set before the files are written
    host = rig.host("bee")
    job_id, _n, out = finished(rig, tmp_path, host)
    out.rmdir()
    try:
        jobclient.get_outputs(rig.store, job_id)
    except jobclient.JobError:
        pass
    assert jobclient.fetched_at(rig.store, job_id) is None


def test_retry_clears_the_fetched_mark(rig, tmp_path):
    # bug: a retried job still says it was fetched, so its new outputs are skipped (AC12)
    host = rig.host("bee", spawn=failing_spawn)
    job_id = jobclient.send(rig.store, make_job(tmp_path), rig.peer("bee"), out_dir=tmp_path)
    n = int(job_id.rsplit("-", 1)[1])
    wait_for(lambda: host.js._load(n)["status"] == "failed")
    record = Sent(rig.store).list()[0]
    Sent(rig.store).set_fetched(record.peer_fp, n, 123.0)
    assert jobclient.fetched_at(rig.store, job_id) == 123.0
    jobclient.retry(rig.store, job_id)
    assert jobclient.fetched_at(rig.store, job_id) is None


def test_reach_is_ok_gone_or_unreachable(rig, tmp_path):
    # bug: a deleted job or an unpaired peer looks like a temporary outage (or the reverse) (AC7, AC8)
    host = rig.host("bee")
    job_id, n, _out = finished(rig, tmp_path, host)
    [row] = jobclient.list_jobs(rig.store)
    assert row.reach == "ok"
    host.js.remove(n, rig.me.fingerprint)
    [row] = jobclient.list_jobs(rig.store)
    assert (row.reach, row.id) == ("gone", job_id)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        closed = s.getsockname()[1]
    _, ident_ = rig.make_machine("down")
    rig.pair("down", closed, ident_)
    Sent(rig.store).add(
        Record(ident_.fingerprint, "down", 4, "dub", "/o", 1.0, {"status": "running", "n": 4})
    )
    rows = {r.peer: r for r in jobclient.list_jobs(rig.store)}
    assert (rows["down"].reach, rows["down"].status) == ("unreachable", "running")
    Peers(rig.store).remove("down")
    rows = {r.peer: r for r in jobclient.list_jobs(rig.store)}
    assert rows["down"].reach == "gone"
