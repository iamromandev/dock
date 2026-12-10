"""get_outputs and the jouts/jget ops: hash-checked outputs written next to where the job was sent from."""

import shutil
import threading

import pytest
from hostkit.mesh import jobclient, wire
from hostkit.mesh.jobclient import JobError

from jobdata import make_job, wait_for
from test_job_list import blocking_spawn


def finished(rig, tmp_path, host, **kw):
    """A job sent from tmp_path/sent/out that has run to done; (id, number, its out folder here)."""
    out = tmp_path / "sent" / "out"
    out.mkdir(parents=True)
    job_id = jobclient.send(
        rig.store, make_job(tmp_path / "sent", **kw), rig.peer(host.ident.name), out_dir=out
    )
    n = int(job_id.rsplit("-", 1)[1])
    wait_for(lambda: host.js._load(n)["status"] == "done")
    return job_id, n, out


def test_get_writes_the_output_into_the_original_folder_and_never_overwrites(rig, tmp_path):
    # bug: output written elsewhere, a second get overwriting the first copy, or --to ignored (AC6)
    host = rig.host("bee")
    job_id, _n, out = finished(rig, tmp_path, host)
    seen = []
    assert jobclient.get_outputs(rig.store, job_id, progress=lambda *a: seen.append(a)) == [out / "out.wav"]
    assert (out / "out.wav").read_bytes() == b"wav bee"
    assert seen[-1][:2] == (7, 7)
    assert jobclient.get_outputs(rig.store, job_id) == [out / "out-1.wav"]
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    assert jobclient.get_outputs(rig.store, job_id, to=elsewhere) == [elsewhere / "out.wav"]
    assert sorted(p.name for p in out.iterdir()) == ["out-1.wav", "out.wav"]  # no part files, no input copy


def test_a_file_that_arrives_different_is_not_kept_and_leaves_no_part_file(rig, tmp_path):
    # bug: a corrupted or swapped output saved under its final name (NFR3)
    host = rig.host("bee")
    job_id, n, out = finished(rig, tmp_path, host)
    host.js.outputs(n, rig.me.fingerprint)  # the hashes are fixed now
    (host.js.dir(n) / "out" / "out.wav").write_bytes(b"WAV BEE")  # same size, other bytes
    with pytest.raises(JobError, match="hash mismatch"):
        jobclient.get_outputs(rig.store, job_id)
    assert list(out.iterdir()) == []


@pytest.mark.parametrize(
    ("case", "text"),
    [("running", "has not finished"), ("deleted", "no longer has that job"), ("folder", "is gone")],
)
def test_get_explains_why_there_is_nothing_to_fetch(rig, tmp_path, case, text):
    # bug: a raw "not finished" / "no such job", or output dumped into a folder that was removed meanwhile
    go = threading.Event()
    host = rig.host("bee", spawn=blocking_spawn(go) if case == "running" else None)
    if case == "running":
        out = tmp_path / "sent" / "out"
        out.mkdir(parents=True)
        job_id = jobclient.send(rig.store, make_job(tmp_path / "sent"), rig.peer("bee"), out_dir=out)
        wait_for(lambda: host.js._load(int(job_id[4:]))["status"] == "running")
    else:
        job_id, n, out = finished(rig, tmp_path, host)
        if case == "deleted":
            shutil.rmtree(host.js.dir(n))
        else:
            shutil.rmtree(out)
    try:
        with pytest.raises(JobError, match=text):
            jobclient.get_outputs(rig.store, job_id)
    finally:
        go.set()


@pytest.mark.parametrize("case", ["other peer", "linked output", "busy"])
def test_jget_refuses_what_is_not_the_callers_own_regular_file_or_has_no_slot(rig, tmp_path, case):
    # bug: another peer reading a job's outputs; a link planted in out/ leaking a file; weights and jobs not sharing slots
    host = rig.host("bee")
    _id, n, _out = finished(rig, tmp_path, host)
    host.js.outputs(n, rig.me.fingerprint)
    if case == "busy":  # no transfer slot is free (weight transfers take them too)
        host.live.gw.max_weight_transfers = 0
    me, peer = rig.me, rig.peer("bee")
    if case == "other peer":
        me = rig.other
    if case == "linked output":
        secret = tmp_path / "secret"
        secret.write_bytes(b"wav bee")
        target = host.js.dir(n) / "out" / "out.wav"
        target.unlink()
        target.symlink_to(secret)
    with jobclient._session(me, peer, None) as (tls, _io):
        wire.write_header(tls, {"op": "jget", "n": n, "index": 0})
        reply = wire.read_header(tls)
    assert (
        reply
        == {
            "other peer": {"ok": False, "error": "no such job"},
            "linked output": {"ok": False, "error": "not available"},
            "busy": {"ok": False, "error": "busy"},
        }[case]
    )
